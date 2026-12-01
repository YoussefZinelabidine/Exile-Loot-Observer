import subprocess
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend.crawler import supervise
from backend.crawler.supervise import (
    DailyLog,
    SingleInstanceLock,
    run_supervisor,
)

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self, now: datetime = T0) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kw) -> None:
        self.now += timedelta(**kw)


class FakeChild:
    def __init__(
        self,
        code: int = 0,
        lines: Iterable[str] = (),
        *,
        on_wait: Callable[[], None] | None = None,
        wait_raises: BaseException | list[BaseException] | None = None,
        exits_at: str = "self",  # when a stop request succeeds: self / terminate / kill
    ) -> None:
        self.stdout = lines
        self.code = code
        self.on_wait = on_wait
        if isinstance(wait_raises, list):
            self.wait_raises = list(wait_raises)
        else:
            self.wait_raises = [wait_raises] if wait_raises else []
        self.exits_at = exits_at
        self.events: list[tuple] = []
        self.terminated = False
        self.killed = False
        self.stopped = False

    def poll(self):
        return self.code if self.stopped else None

    def wait(self, timeout=None):
        self.events.append(("wait", timeout))
        if self.wait_raises:
            raise self.wait_raises.pop(0)
        if timeout is None:
            if self.on_wait:
                self.on_wait()
            self.stopped = True
            return self.code
        level = 2 if self.killed else 1 if self.terminated else 0
        if level >= {"self": 0, "terminate": 1, "kill": 2}[self.exits_at]:
            self.stopped = True
            return self.code
        raise subprocess.TimeoutExpired("child", timeout)

    def terminate(self):
        self.events.append(("terminate",))
        self.terminated = True

    def kill(self):
        self.events.append(("kill",))
        self.killed = True


class Harness:
    def __init__(self, tmp_path: Path, children: list[FakeChild]) -> None:
        self.dir = tmp_path
        self.clock = FakeClock()
        self.children = list(children)
        self.launched = 0
        self.sleeps: list[float] = []
        self.alerts: list[tuple[str, str]] = []
        self.echoed: list[str] = []

    def launcher(self) -> FakeChild:
        self.launched += 1
        return self.children.pop(0)

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock.advance(seconds=seconds)

    def alert(self, message: str, *, level: str = "error") -> None:
        self.alerts.append((message, level))

    def run(self) -> int:
        return run_supervisor(
            self.dir,
            launcher=self.launcher,
            clock=self.clock,
            sleep=self.sleep,
            alert=self.alert,
            echo=self.echoed.append,
            grace_timeout=30,
            terminate_timeout=10,
        )

    def messages(self) -> list[str]:
        return [m for m, _ in self.alerts]


def test_child_exit_0_stops_with_0(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(0)])
    assert h.run() == 0
    assert h.launched == 1 and h.alerts == [] and h.sleeps == []


def test_child_exit_1_is_a_refusal_never_restarted(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(1), FakeChild(0)])
    assert h.run() == 1
    assert h.launched == 1
    assert h.messages() == ["crawler stopped by a refusal; not restarted"]
    assert h.sleeps == []


@pytest.mark.parametrize("code", [3, 2, -9, 137])
def test_crash_alerts_waits_and_restarts(tmp_path, code) -> None:
    h = Harness(tmp_path, [FakeChild(code), FakeChild(0)])
    assert h.run() == 0
    assert h.launched == 2
    assert h.sleeps == [300]
    assert len(h.alerts) == 1 and "crashed" in h.alerts[0][0] and "5 min" in h.alerts[0][0]


def test_backoff_sequence(tmp_path) -> None:
    # 5 crashes, each after 4 h of running: no give-up, no 6 h reset.
    h = Harness(tmp_path, [])
    h.children = [FakeChild(3, on_wait=lambda: h.clock.advance(hours=4)) for _ in range(5)] + [
        FakeChild(0)
    ]
    assert h.run() == 0
    assert h.sleeps == [300, 600, 1200, 2400, 3600]


def test_backoff_cap_stays_at_60_min(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(supervise, "GIVE_UP_CRASHES", 99)
    h = Harness(tmp_path, [FakeChild(3) for _ in range(7)] + [FakeChild(0)])
    assert h.run() == 0
    assert h.sleeps == [300, 600, 1200, 2400, 3600, 3600, 3600]


def test_backoff_resets_after_6h_of_running(tmp_path) -> None:
    h = Harness(tmp_path, [])
    h.children = [
        FakeChild(3),
        FakeChild(3),
        FakeChild(3, on_wait=lambda: h.clock.advance(hours=6)),
        FakeChild(3),
        FakeChild(0),
    ]
    assert h.run() == 0
    assert h.sleeps == [300, 600, 300, 600]


def test_5h59_does_not_reset(tmp_path) -> None:
    h = Harness(tmp_path, [])
    h.children = [
        FakeChild(3),
        FakeChild(3, on_wait=lambda: h.clock.advance(hours=5, minutes=59)),
        FakeChild(0),
    ]
    assert h.run() == 0
    assert h.sleeps == [300, 600]


def test_gives_up_after_6_crashes_in_24h(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(3) for _ in range(7)])
    assert h.run() == 2
    assert h.launched == 6
    assert h.messages()[-1] == "crawler gave up after repeated crashes"
    assert len(h.sleeps) == 5


def test_old_crashes_age_out_of_the_24h_window(tmp_path) -> None:
    h = Harness(tmp_path, [])
    # each child runs 5 h (no reset), so crashes are 5 h + wait apart: never 6 inside 24 h
    h.children = [FakeChild(3, on_wait=lambda: h.clock.advance(hours=5)) for _ in range(8)] + [
        FakeChild(0)
    ]
    assert h.run() == 0
    assert h.launched == 9


def test_launch_failure_counts_as_a_crash(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(0)])
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise OSError("no python")
        return h.launcher()

    code = run_supervisor(
        tmp_path,
        launcher=flaky,
        clock=h.clock,
        sleep=h.sleep,
        alert=h.alert,
        echo=h.echoed.append,
    )
    assert code == 0 and h.sleeps == [300]


def test_alert_failure_does_not_stop_the_supervisor(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(3), FakeChild(0)])

    def boom(message, *, level="error"):
        raise RuntimeError("webhook down")

    code = run_supervisor(
        tmp_path, launcher=h.launcher, clock=h.clock, sleep=h.sleep, alert=boom, echo=lambda s: None
    )
    assert code == 0 and h.launched == 2


def test_lock_held_exits_2(tmp_path, capsys) -> None:
    other = SingleInstanceLock(tmp_path / "crawler-supervisor.lock")
    assert other.acquire()
    try:
        h = Harness(tmp_path, [FakeChild(0)])
        assert h.run() == 2
        assert h.launched == 0
        assert "already running" in capsys.readouterr().err
    finally:
        other.release()
    # released: a new supervisor can start
    assert Harness(tmp_path, [FakeChild(0)]).run() == 0


def test_lock_is_released_after_a_normal_run(tmp_path) -> None:
    assert Harness(tmp_path, [FakeChild(0)]).run() == 0
    lock = SingleInstanceLock(tmp_path / "crawler-supervisor.lock")
    assert lock.acquire()
    lock.release()


def test_not_configured_exits_2(capsys) -> None:
    assert run_supervisor(None) == 2
    assert "ELO_DATA_DIR is not set" in capsys.readouterr().err


def test_main_without_data_dir_exits_2(monkeypatch) -> None:
    from types import SimpleNamespace

    import backend.common.config as config

    monkeypatch.setattr(
        config, "get_settings", lambda: SimpleNamespace(log_level="INFO", data_dir=None)
    )
    assert supervise.main() == 2


def test_ctrl_c_lets_the_child_exit_by_itself_first(tmp_path) -> None:
    child = FakeChild(0, wait_raises=KeyboardInterrupt())
    h = Harness(tmp_path, [child])
    assert h.run() == 0
    assert child.events == [("wait", None), ("wait", 30)]
    assert h.launched == 1 and h.alerts == []


def test_ctrl_c_terminates_after_the_grace_period(tmp_path) -> None:
    child = FakeChild(0, wait_raises=KeyboardInterrupt(), exits_at="terminate")
    assert Harness(tmp_path, [child]).run() == 0
    assert child.events == [("wait", None), ("wait", 30), ("terminate",), ("wait", 10)]


def test_ctrl_c_kills_a_child_that_ignores_terminate(tmp_path) -> None:
    child = FakeChild(0, wait_raises=KeyboardInterrupt(), exits_at="kill")
    assert Harness(tmp_path, [child]).run() == 0
    assert child.events == [
        ("wait", None),
        ("wait", 30),
        ("terminate",),
        ("wait", 10),
        ("kill",),
        ("wait", 10),
    ]


def test_ctrl_c_during_the_backoff_wait_exits_0(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(3), FakeChild(0)])

    def interrupted(seconds):
        raise KeyboardInterrupt

    code = run_supervisor(
        tmp_path,
        launcher=h.launcher,
        clock=h.clock,
        sleep=interrupted,
        alert=h.alert,
        echo=h.echoed.append,
    )
    assert code == 0 and h.launched == 1


def test_child_output_and_supervisor_lines_go_to_the_daily_file(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(0, ["line one", "line two"])])
    assert h.run() == 0
    log = (tmp_path / "logs" / "crawler-2026-12-01.log").read_text(encoding="utf-8")
    assert "line one\nline two\n" in log
    assert "supervisor: starting the crawler" in log
    assert "line one" in h.echoed


def test_log_routing_switches_at_utc_midnight(tmp_path) -> None:
    h = Harness(tmp_path, [])
    h.clock.now = datetime(2026, 12, 1, 23, 59, 58, tzinfo=UTC)

    def lines():
        yield "before midnight"
        h.clock.advance(seconds=5)
        yield "after midnight"

    h.children = [FakeChild(0, lines())]
    assert h.run() == 0
    day1 = (tmp_path / "logs" / "crawler-2026-12-01.log").read_text(encoding="utf-8")
    day2 = (tmp_path / "logs" / "crawler-2026-12-02.log").read_text(encoding="utf-8")
    assert "before midnight" in day1 and "after midnight" not in day1
    assert "after midnight" in day2 and "before midnight" not in day2


def test_midnight_uses_utc_not_local_time(tmp_path) -> None:
    plus2 = timezone(timedelta(hours=2))
    log = DailyLog(tmp_path / "logs", echo=lambda s: None)
    log.write(datetime(2026, 12, 2, 1, 0, tzinfo=plus2), "x")  # 23:00 UTC on 1 Dec
    log.close()
    assert (tmp_path / "logs" / "crawler-2026-12-01.log").exists()


def _touch(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("x", encoding="utf-8")
    return path


def test_old_logs_are_deleted_at_start(tmp_path) -> None:
    logs = tmp_path / "logs"
    old = _touch(logs, "crawler-2026-10-01.log")
    edge_keep = _touch(logs, "crawler-2026-11-01.log")  # exactly 30 days before 2026-12-01
    edge_drop = _touch(logs, "crawler-2026-10-31.log")
    recent = _touch(logs, "crawler-2026-11-30.log")
    other = _touch(logs, "pipeline-2026-01-01.log")
    odd = _touch(logs, "crawler-notes.log")
    assert Harness(tmp_path, [FakeChild(0)]).run() == 0
    assert not old.exists() and not edge_drop.exists()
    assert edge_keep.exists() and recent.exists() and other.exists() and odd.exists()


def test_cleanup_also_runs_at_the_day_switch(tmp_path) -> None:
    logs = tmp_path / "logs"
    log = DailyLog(logs, echo=lambda s: None)
    log.write(datetime(2026, 12, 1, 12, 0, tzinfo=UTC), "a")
    soon_old = _touch(logs, "crawler-2026-11-02.log")  # kept on 1 Dec, dropped on 3 Dec
    log.write(datetime(2026, 12, 1, 13, 0, tzinfo=UTC), "b")
    assert soon_old.exists()
    log.write(datetime(2026, 12, 3, 0, 1, tzinfo=UTC), "c")
    log.close()
    assert not soon_old.exists()


def test_logs_folder_is_created(tmp_path) -> None:
    target = tmp_path / "fresh"
    assert Harness(target, [FakeChild(0)]).run() == 0
    assert (target / "logs").is_dir()


def test_popen_launcher_command_line(monkeypatch) -> None:
    seen = {}

    def fake_popen(cmd, **kw):
        seen["cmd"] = cmd
        seen["kw"] = kw
        return object()

    monkeypatch.setattr(supervise.subprocess, "Popen", fake_popen)
    supervise.popen_launcher()
    assert seen["cmd"] == [supervise.sys.executable, "-m", "backend.crawler.run"]
    assert seen["kw"]["stderr"] == subprocess.STDOUT
    assert "cwd" not in seen["kw"]


# --- stop marker, exit codes 4 and 5 ----------------------------------------------------------


def marker(tmp_path: Path) -> Path:
    return tmp_path / "crawler-stopped.txt"


def test_refusal_writes_the_stop_marker(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(1)])
    assert h.run() == 1
    text = marker(tmp_path).read_text(encoding="utf-8")
    assert "refusal" in text and "2026-12-01 12:00:00 UTC" in text


def test_give_up_writes_the_stop_marker(tmp_path) -> None:
    h = Harness(tmp_path, [FakeChild(3) for _ in range(6)])
    assert h.run() == 2
    assert "gave up after repeated crashes" in marker(tmp_path).read_text(encoding="utf-8")


def test_other_stops_write_no_marker(tmp_path) -> None:
    assert Harness(tmp_path, [FakeChild(0)]).run() == 0
    assert Harness(tmp_path, [FakeChild(4)]).run() == 2
    assert Harness(tmp_path, [FakeChild(5)]).run() == 2
    assert Harness(tmp_path, [FakeChild(3), FakeChild(0)]).run() == 0
    assert not marker(tmp_path).exists()


def test_start_is_refused_while_the_marker_exists(tmp_path) -> None:
    marker(tmp_path).write_text("crawler stopped by a refusal\nstopped at x\n", encoding="utf-8")
    h = Harness(tmp_path, [FakeChild(0)])
    assert h.run() == 1
    assert h.launched == 0
    assert h.messages() == [
        "crawler start refused: crawler-stopped.txt exists (crawler stopped by a refusal); "
        "delete it after checking the log"
    ]
    assert marker(tmp_path).exists()  # code never deletes it


def test_existing_marker_is_kept_when_the_child_refuses_again(tmp_path) -> None:
    # The child (run directly) wrote the marker first; the supervisor must not fail or change it.
    def child_writes_marker() -> None:
        marker(tmp_path).write_text("written by the crawler\nstopped at y\n", encoding="utf-8")

    h = Harness(tmp_path, [FakeChild(1, on_wait=child_writes_marker)])
    assert h.run() == 1
    assert marker(tmp_path).read_text(encoding="utf-8").startswith("written by the crawler")


@pytest.mark.parametrize(("code", "text"), [(4, "not configured"), (5, "already running")])
def test_child_exit_4_and_5_are_never_restarted(tmp_path, code, text) -> None:
    h = Harness(tmp_path, [FakeChild(code), FakeChild(0)])
    assert h.run() == 2
    assert h.launched == 1 and h.sleeps == []
    assert len(h.alerts) == 1 and text in h.alerts[0][0]


def test_second_ctrl_c_during_the_grace_wait_still_terminates_the_child(tmp_path) -> None:
    child = FakeChild(
        0, wait_raises=[KeyboardInterrupt(), KeyboardInterrupt()], exits_at="terminate"
    )
    assert Harness(tmp_path, [child]).run() == 0
    assert child.events == [("wait", None), ("wait", 30), ("terminate",), ("wait", 10)]


def test_ctrl_c_during_the_terminate_wait_still_kills_the_child(tmp_path) -> None:
    child = FakeChild(
        0,
        wait_raises=[KeyboardInterrupt(), KeyboardInterrupt(), KeyboardInterrupt()],
        exits_at="kill",
    )
    assert Harness(tmp_path, [child]).run() == 0
    assert ("terminate",) in child.events and ("kill",) in child.events


def test_marker_write_failure_is_alerted_by_the_supervisor(tmp_path, monkeypatch) -> None:
    import builtins

    import backend.crawler.guard as guard

    def deny(path, *a, **k):
        if Path(path).name == "crawler-stopped.txt":
            raise PermissionError("denied")
        return builtins.open(path, *a, **k)

    monkeypatch.setattr(guard, "open", deny, raising=False)
    h = Harness(tmp_path, [FakeChild(1)])
    assert h.run() == 1
    assert (
        "stop marker could not be written: disable the ELO crawler task (PermissionError)"
        in h.messages()
    )
    assert h.messages()[-1] == "crawler stopped by a refusal; not restarted"
