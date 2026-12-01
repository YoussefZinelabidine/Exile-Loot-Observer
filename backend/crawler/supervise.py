"""The crawler supervisor: `python -m backend.crawler.supervise`.

Runs `python -m backend.crawler.run` as a child process (same Python, same working directory) and
restarts it after a crash. It never changes what the crawler may do: every safety rule (limiter,
budget, breaker, hard stop) lives in the child.

What the child's exit code means:

    0      stopped on its own (caps, Ctrl+C): the supervisor stops too (exit 0).
    1      stopped by a refusal: alert "crawler stopped by a refusal; not restarted", the stop
           marker is written, never restarted; the supervisor exits 1. On Windows a child ended
           from Task Manager (or by terminate) also exits 1, so it counts as a refusal: not
           restarted, marker written (the safe side).
    4      not configured (settings, salt, contact info): alert, no marker, not restarted; exit 2.
    5      another crawler already holds `crawler.lock`: alert, no marker, not restarted; exit 2.
    3/any  crash or kill: alert, wait, restart. The wait is 5, 10, 20, 40 minutes, then 60 minutes.
           It starts over at 5 minutes when the child had run 6 hours or more before crashing.
           After 6 crashes within a rolling 24 hours the supervisor writes the stop marker, alerts
           "crawler gave up after repeated crashes" and exits 2.

Known, accepted gap (decision P3-33): a native crash of the child (a non-Python exit code)
while it holds an in-memory stop that could not be saved because the DB was down is restarted.

Stop marker `ELO_DATA_DIR/crawler-stopped.txt` (reason and UTC time): while it exists every start
is refused (supervisor exit 1 with an alert). Only the owner deletes it, after checking the log.

Supervisor exit codes: 0 child exited 0 or Ctrl+C, 1 refusal or start refused by the marker, 2 gave
up / child not configured / child already running / ELO_DATA_DIR not set / another supervisor is
already running.

One supervisor at a time: an OS lock on `ELO_DATA_DIR/crawler-supervisor.lock` (released by the OS
if the supervisor dies, so a crash never leaves a stale lock). Ctrl+C: the child gets the console
Ctrl+C too, so it has 30 s to exit by itself; then it is terminated, 10 s later killed (a
second Ctrl+C skips the remaining wait, never leaves the child running). Exit 0.

Logs: the child's output (stdout and stderr) and the supervisor's own lines go to
`ELO_DATA_DIR/logs/crawler-YYYY-MM-DD.log` (UTC day; a new file at UTC midnight) and the console.
`crawler-*.log` files older than 30 days are deleted at start and at each day switch.
"""

import queue
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import IO, Final, Protocol

from backend.crawler.clock import Clock, SleepFn, system_clock, system_sleep
from backend.crawler.guard import (
    SingleInstanceLock,
    start_refused_message,
    stop_marker_reason,
    write_stop_marker,
)
from backend.crawler.leagues import AlertFn, _default_alert

__all__ = ["SingleInstanceLock", "Supervisor", "main", "run_supervisor"]

CHILD_COMMAND: Final[tuple[str, ...]] = ("-m", "backend.crawler.run")
BACKOFF_MINUTES: Final[tuple[int, ...]] = (5, 10, 20, 40, 60)
RESET_AFTER: Final[timedelta] = timedelta(hours=6)
GIVE_UP_CRASHES: Final[int] = 6
GIVE_UP_WINDOW: Final[timedelta] = timedelta(hours=24)
LOG_KEEP_DAYS: Final[int] = 30
GRACE_SECONDS: Final[float] = 30.0  # Ctrl+C: the child gets this long to exit by itself
TERMINATE_SECONDS: Final[float] = 10.0  # then terminate; after this, kill
LOCK_NAME: Final[str] = "crawler-supervisor.lock"
_LOG_RE: Final = re.compile(r"^crawler-(\d{4}-\d{2}-\d{2})\.log$")

EXIT_OK: Final[int] = 0
EXIT_REFUSAL: Final[int] = 1
EXIT_STOPPED: Final[int] = 2
EXIT_CHILD_NOT_CONFIGURED: Final[int] = 4  # crawler exit codes (see run.py)
EXIT_CHILD_ALREADY_RUNNING: Final[int] = 5


class ChildProcess(Protocol):
    """The part of `subprocess.Popen` the supervisor uses (a fake in tests)."""

    stdout: Iterable[str] | None

    def poll(self) -> int | None: ...
    def wait(self, timeout: float | None = None) -> int: ...
    def terminate(self) -> None: ...
    def kill(self) -> None: ...


Launcher = Callable[[], ChildProcess]
Echo = Callable[[str], None]


def popen_launcher() -> ChildProcess:
    """Start the crawler in the same Python and working directory; stderr joins stdout."""
    import os

    env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
    return subprocess.Popen(
        [sys.executable, *CHILD_COMMAND],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=env,
    )


def console_echo(line: str) -> None:
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except (UnicodeEncodeError, OSError):
        try:
            sys.stdout.write(line.encode("ascii", "replace").decode("ascii") + "\n")
            sys.stdout.flush()
        except OSError:
            pass


class DailyLog:
    """Writes lines to `logs/crawler-YYYY-MM-DD.log` by the UTC day of each line's timestamp."""

    def __init__(self, logs_dir: Path, echo: Echo = console_echo) -> None:
        self._dir = logs_dir
        self._echo = echo
        self._day: date | None = None
        self._file: IO[str] | None = None
        logs_dir.mkdir(parents=True, exist_ok=True)

    def path_for(self, day: date) -> Path:
        return self._dir / f"crawler-{day.isoformat()}.log"

    def write(self, when: datetime, text: str) -> None:
        day = when.astimezone(UTC).date()
        if day != self._day or self._file is None:
            self._switch(day)
        assert self._file is not None
        self._file.write(text + "\n")
        self._file.flush()
        self._echo(text)

    def _switch(self, day: date) -> None:
        self.close()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._file = open(self.path_for(day), "a", encoding="utf-8", errors="replace")  # noqa: SIM115
        self._day = day
        self.cleanup(day)

    def cleanup(self, today: date) -> None:
        """Delete `crawler-*.log` files dated more than 30 days before `today`."""
        oldest_kept = today - timedelta(days=LOG_KEEP_DAYS)
        for path in self._dir.glob("crawler-*.log"):
            match = _LOG_RE.match(path.name)
            if match is None:
                continue
            try:
                if date.fromisoformat(match.group(1)) < oldest_kept:
                    path.unlink()
            except (ValueError, OSError):
                continue

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def _format(when: datetime, level: str, message: str) -> str:
    stamp = when.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S")
    return f"{stamp} {level} supervisor: {message}"


class Supervisor:
    def __init__(
        self,
        *,
        data_dir: Path,
        launcher: Launcher = popen_launcher,
        clock: Clock = system_clock,
        sleep: SleepFn = system_sleep,
        alert: AlertFn | None = None,
        echo: Echo = console_echo,
        grace_timeout: float = GRACE_SECONDS,
        terminate_timeout: float = TERMINATE_SECONDS,
    ) -> None:
        self._data_dir = data_dir
        self._launcher = launcher
        self._clock = clock
        self._sleep = sleep
        self._alert = alert or _default_alert
        self._echo = echo
        self._grace_timeout = grace_timeout
        self._terminate_timeout = terminate_timeout
        self._log = DailyLog(data_dir / "logs", echo)

    def _say(self, message: str, level: str = "INFO") -> None:
        now = self._clock()
        self._log.write(now, _format(now, level, message))

    def _send_alert(self, message: str, level: str = "error") -> None:
        try:
            self._alert(message, level=level)
        except Exception as exc:  # an alert failure must never stop the supervisor
            self._say(f"alert failed ({type(exc).__name__})", "WARNING")

    def run(self) -> int:
        lock = SingleInstanceLock(self._data_dir / LOCK_NAME)
        if not lock.acquire():
            print(
                "Another crawler supervisor is already running "
                f"(lock: {self._data_dir / LOCK_NAME})",
                file=sys.stderr,
            )
            return EXIT_STOPPED
        try:
            self._log.cleanup(self._clock().astimezone(UTC).date())
            return self._loop()
        except KeyboardInterrupt:  # Ctrl+C while waiting between restarts
            self._say("Ctrl+C: stopping")
            return EXIT_OK
        finally:
            self._log.close()
            lock.release()

    def _loop(self) -> int:
        crashes: list[datetime] = []
        backoff_step = 0
        while True:
            reason = stop_marker_reason(self._data_dir)
            if reason is not None:
                message = start_refused_message(reason)
                self._say(message, "ERROR")
                self._send_alert(message)
                return EXIT_REFUSAL
            started = self._clock()
            self._say("starting the crawler")
            code = self._run_child()
            if code == "interrupted":
                return EXIT_OK
            if code == 0:
                self._say("crawler exited 0; supervisor stops")
                return EXIT_OK
            if code == 1:
                self._say("crawler stopped by a refusal; not restarted", "ERROR")
                write_stop_marker(
                    self._data_dir, "crawler stopped by a refusal", self._clock(), self._send_alert
                )
                self._send_alert("crawler stopped by a refusal; not restarted")
                return EXIT_REFUSAL
            if code == EXIT_CHILD_NOT_CONFIGURED:
                self._say("crawler is not configured; not restarted", "ERROR")
                self._send_alert("crawler is not configured; not restarted")
                return EXIT_STOPPED
            if code == EXIT_CHILD_ALREADY_RUNNING:
                self._say("another crawler is already running; not restarted", "ERROR")
                self._send_alert("another crawler is already running; not restarted")
                return EXIT_STOPPED
            now = self._clock()
            if now - started >= RESET_AFTER:
                backoff_step = 0
            crashes = [t for t in crashes if now - t < GIVE_UP_WINDOW] + [now]
            if len(crashes) >= GIVE_UP_CRASHES:
                self._say(
                    f"crawler crashed (exit code {code}); "
                    f"{len(crashes)} crashes in 24 h; giving up",
                    "ERROR",
                )
                write_stop_marker(
                    self._data_dir, "crawler gave up after repeated crashes", now, self._send_alert
                )
                self._send_alert("crawler gave up after repeated crashes")
                return EXIT_STOPPED
            minutes = BACKOFF_MINUTES[min(backoff_step, len(BACKOFF_MINUTES) - 1)]
            backoff_step += 1
            self._say(f"crawler crashed (exit code {code}); restarting in {minutes} min", "ERROR")
            self._send_alert(f"crawler crashed (exit code {code}); restarting in {minutes} min")
            self._sleep(minutes * 60)

    def _run_child(self) -> int | str:
        """Run one child to its end. Returns its exit code, -1 if it could not start, or
        'interrupted' after Ctrl+C (the child is already stopped)."""
        try:
            child = self._launcher()
        except OSError as exc:
            self._say(f"could not start the crawler ({type(exc).__name__})", "ERROR")
            return -1
        try:
            self._pump(child)
            return child.wait()
        except KeyboardInterrupt:
            self._say("Ctrl+C: stopping the crawler")
            self._stop_child(child)
            return "interrupted"

    def _pump(self, child: ChildProcess) -> None:
        """Route the child's output line by line to the log file of the line's UTC day."""
        lines: queue.Queue[tuple[datetime, str] | None] = queue.Queue()
        stream = child.stdout

        def read() -> None:
            try:
                for line in stream or ():
                    lines.put((self._clock(), line.rstrip("\r\n")))
            except (OSError, ValueError):
                pass
            finally:
                lines.put(None)

        thread = threading.Thread(target=read, name="crawler-output", daemon=True)
        thread.start()
        while True:
            try:
                item = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                break
            self._log.write(item[0], item[1])
        thread.join(timeout=1.0)

    def _stop_child(self, child: ChildProcess) -> None:
        """Ctrl+C: the child got the console Ctrl+C too, so first let it exit by itself; then
        terminate it, wait, and kill it as the last resort."""
        try:
            child.wait(timeout=self._grace_timeout)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass  # a second Ctrl+C during the grace wait goes straight to terminate
        child.terminate()
        try:
            child.wait(timeout=self._terminate_timeout)
            return
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            pass
        child.kill()
        try:
            child.wait(timeout=self._terminate_timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            self._say("the crawler did not stop after kill", "ERROR")


def run_supervisor(data_dir: Path | None, **kwargs) -> int:
    """Exit code 2 when ELO_DATA_DIR is not set; otherwise run the supervisor."""
    if data_dir is None:
        print("ELO_DATA_DIR is not set", file=sys.stderr)
        return EXIT_STOPPED
    return Supervisor(data_dir=Path(data_dir), **kwargs).run()


def main() -> int:
    from backend.common.config import get_settings
    from backend.crawler.logsetup import configure_logging

    settings = get_settings()
    configure_logging(settings.log_level)
    return run_supervisor(settings.data_dir)


if __name__ == "__main__":
    raise SystemExit(main())
