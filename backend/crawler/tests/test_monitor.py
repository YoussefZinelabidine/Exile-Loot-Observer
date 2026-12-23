import json
from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest

from backend.common.models import DataVersion, League
from backend.crawler import monitor
from backend.crawler.errors import CircuitOpenError, CrawlerError
from backend.crawler.monitor import (
    LEAGUES_CACHE_NAME,
    NEW_LEAGUE_NAME,
    UPSTREAM_NAME,
    check_upstream,
    detect_new_league,
    pause_reason,
    read_leagues,
    run_monitor,
)

from .ggg_shapes import json_response, make_client, standard_leagues


class Counting:
    """A leagues endpoint that counts requests."""

    def __init__(self, body=None, status=200) -> None:
        self.body = body if body is not None else standard_leagues("Covens")
        self.status = status
        self.requests: list[httpx.Request] = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return json_response(self.body, self.status)


class Alerts(list):
    def __call__(self, message, **kwargs):
        self.append(message)


# ---- leagues: through the limiter, cached 6 h --------------------------------------------------


def test_leagues_read_once_per_six_hours(tmp_path, store, clock) -> None:
    server = Counting()
    client = make_client(store, clock, server)
    first, cached = read_leagues(client, tmp_path, clock.now)
    assert not cached and len(server.requests) == 1
    assert len(store.request_times("ladder-view", clock.now - timedelta(minutes=5))) == 1
    clock.advance(6 * 3600 - 60)
    again, cached = read_leagues(client, tmp_path, clock.now)
    assert cached and len(server.requests) == 1
    assert [lg.id for lg in again] == [lg.id for lg in first]
    assert again[0].start_at == first[0].start_at
    clock.advance(120)  # now over six hours
    _, cached = read_leagues(client, tmp_path, clock.now)
    assert not cached and len(server.requests) == 2


def test_failed_read_writes_no_cache(tmp_path, store, clock) -> None:
    server = Counting(status=500)
    client = make_client(store, clock, server)
    with pytest.raises(CrawlerError):
        read_leagues(client, tmp_path, clock.now)
    assert not (tmp_path / LEAGUES_CACHE_NAME).exists()


def test_corrupt_cache_is_read_again(tmp_path, store, clock) -> None:
    (tmp_path / LEAGUES_CACHE_NAME).write_text("{not json", encoding="utf-8")
    server = Counting()
    _, cached = read_leagues(make_client(store, clock, server), tmp_path, clock.now)
    assert not cached and len(server.requests) == 1


def test_hard_stop_blocks_the_read(tmp_path, store, clock) -> None:
    store.set_hard_stop("test", clock.now)
    server = Counting()
    with pytest.raises(CircuitOpenError):
        read_leagues(make_client(store, clock, server), tmp_path, clock.now)
    assert server.requests == []


def test_429_trips_the_shared_breaker(tmp_path, store, clock) -> None:
    def handler(req):
        return httpx.Response(429, headers={"Retry-After": "90"})

    with pytest.raises(CrawlerError):
        read_leagues(make_client(store, clock, handler), tmp_path, clock.now)
    assert store.breaker_state() is not None
    assert not (tmp_path / LEAGUES_CACHE_NAME).exists()


# ---- new league --------------------------------------------------------------------------------


def parsed(challenge="Covens", start_at="2026-11-20T20:00:00Z"):
    from backend.crawler.leagues import parse_leagues

    return parse_leagues(standard_leagues(challenge, start_at))


def test_unknown_challenge_league_is_recorded_and_alerted_once(tmp_path, clock) -> None:
    alerts = Alerts()
    leagues = parsed("Dunes", "2026-12-20T20:00:00Z")
    record = detect_new_league(leagues, {"Standard", "Covens"}, tmp_path, clock.now, alerts)
    assert record is not None and record["league_id"] == "Dunes"
    assert record["crawl_not_before"].startswith("2026-12-22T20:00:00")
    on_disk = json.loads((tmp_path / NEW_LEAGUE_NAME).read_text(encoding="utf-8"))
    assert on_disk["league_id"] == "Dunes"
    assert len(alerts) == 1 and "Dunes" in alerts[0]
    detect_new_league(leagues, {"Standard", "Covens"}, tmp_path, clock.now, alerts)
    assert len(alerts) == 1  # not again


def test_known_league_and_empty_database_are_not_new(tmp_path, clock) -> None:
    alerts = Alerts()
    assert detect_new_league(parsed(), {"Standard", "Covens"}, tmp_path, clock.now, alerts) is None
    assert detect_new_league(parsed(), set(), tmp_path, clock.now, alerts) is None
    assert alerts == [] and not (tmp_path / NEW_LEAGUE_NAME).exists()


def test_new_league_without_start_date_pauses_from_detection(tmp_path, clock) -> None:
    leagues = parsed("Dunes", None)
    record = detect_new_league(leagues, {"Covens"}, tmp_path, clock.now, Alerts())
    assert record["crawl_not_before"] == (clock.now + timedelta(hours=48)).isoformat()


def test_pause_reason_until_48h_after_start(tmp_path, clock) -> None:
    assert pause_reason(tmp_path, clock.now) is None  # no file
    detect_new_league(
        parsed("Dunes", clock.now.isoformat()), {"Covens"}, tmp_path, clock.now, Alerts()
    )
    assert "Dunes" in pause_reason(tmp_path, clock.now + timedelta(hours=47))
    assert pause_reason(tmp_path, clock.now + timedelta(hours=48)) is None
    (tmp_path / NEW_LEAGUE_NAME).write_text("garbage", encoding="utf-8")
    assert pause_reason(tmp_path, clock.now) is None


def _main_env(tmp_path, monkeypatch, record):
    from types import SimpleNamespace

    from backend.common import config
    from backend.crawler import run

    if record is not None:
        (tmp_path / NEW_LEAGUE_NAME).write_text(json.dumps(record), encoding="utf-8")
    settings = SimpleNamespace(
        data_dir=tmp_path, log_level="INFO", contact_email="a@b.c", project_url="https://x.y"
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(config, "require_account_hash_salt", lambda s: "salt")
    monkeypatch.setattr(run, "configure_logging", lambda level: None)
    called = []
    monkeypatch.setattr(run, "_guarded", lambda *a: called.append(1) or 7)
    return run, called


def test_wait_for_pause_polls_every_15_min_without_requests(tmp_path, clock, caplog) -> None:
    import logging

    from backend.crawler import run

    (tmp_path / NEW_LEAGUE_NAME).write_text(
        json.dumps(
            {"league_id": "Dunes", "crawl_not_before": (clock.now + timedelta(hours=2)).isoformat()}
        ),
        encoding="utf-8",
    )
    with caplog.at_level(logging.INFO):
        run.wait_for_league_pause(tmp_path, clock=clock, sleep=clock.sleep)
    assert clock.sleeps == [900.0] * 8
    waiting = [r for r in caplog.records if "Crawler waiting" in r.getMessage()]
    assert len(waiting) == 2  # one line per hour
    assert pause_reason(tmp_path, clock.now) is None


def test_main_waits_holding_the_lock_then_continues(tmp_path, monkeypatch) -> None:
    run, called = _main_env(tmp_path, monkeypatch, None)
    seen = []

    def fake_wait(data_dir):
        seen.append((data_dir / "crawler.lock").exists())
        # a second start is refused while this one waits
        assert run.SingleInstanceLock(data_dir / "crawler.lock").acquire() is False

    monkeypatch.setattr(run, "wait_for_league_pause", fake_wait)
    assert run.main([]) == 7  # continued into the normal run
    assert seen == [True] and called == [1]


def test_main_ctrl_c_while_waiting_exits_cleanly(tmp_path, monkeypatch) -> None:
    run, called = _main_env(tmp_path, monkeypatch, None)

    def interrupted(data_dir):
        raise KeyboardInterrupt

    monkeypatch.setattr(run, "wait_for_league_pause", interrupted)
    assert run.main([]) == 0 and called == []
    assert not (tmp_path / "crawler-stopped.txt").exists()
    lock = run.SingleInstanceLock(tmp_path / "crawler.lock")
    assert lock.acquire()  # released
    lock.release()


# ---- upstream ----------------------------------------------------------------------------------

SHA = "a" * 40
CURRENT = {"current": {"poe1": {"patch": "3.28.0", "commit": "abc"}}}


def upstream_transport(repoe="3.28.0.5", patch="3.28.0", sha=SHA, fail=()):
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        seen.append(url)
        assert req.headers["User-Agent"].startswith("ELO/")
        if any(f in url for f in fail):
            return httpx.Response(500)
        if url.endswith("/version.txt"):
            return httpx.Response(200, text=f"{repoe}\n")
        if url.endswith("/current.json"):
            return httpx.Response(200, json={"current": {"poe1": {"patch": patch, "commit": "c"}}})
        if "/commits/" in url:
            return httpx.Response(200, json={"sha": sha})
        raise AssertionError(f"unexpected request {url}")

    return handler, seen


def data_client(handler):
    return lambda: httpx.Client(
        headers={"User-Agent": "ELO/1.0 (+https://example.org/elo)"},
        transport=httpx.MockTransport(handler),
    )


ACTIVE = {"repoe": "3.28.0.5", "poere": "3.28.0", "skilltree": SHA[:12]}


def test_matching_versions_do_not_alert(tmp_path, clock) -> None:
    handler, seen = upstream_transport()
    alerts = Alerts()
    result = check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, alerts)
    assert result.checked and alerts == []
    status = json.loads((tmp_path / UPSTREAM_NAME).read_text(encoding="utf-8"))
    assert all(not s["differs"] for s in status["sources"].values())
    assert len(seen) == 3  # version files only, nothing downloaded


def test_changed_upstream_is_reported_once(tmp_path, clock) -> None:
    handler, _ = upstream_transport(repoe="3.28.1.0", patch="3.29.0")
    alerts = Alerts()
    check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, alerts)
    assert len(alerts) == 1 and "repoe" in alerts[0] and "poere" in alerts[0]
    status = json.loads((tmp_path / UPSTREAM_NAME).read_text(encoding="utf-8"))
    assert status["sources"]["repoe"] == {
        "upstream": "3.28.1.0",
        "active": "3.28.0.5",
        "differs": True,
        "error": None,
    }
    assert status["sources"]["skilltree"]["differs"] is False
    clock.advance(7 * 3600)
    check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, alerts)
    assert len(alerts) == 1  # same upstream versions: no second alert
    handler2, _ = upstream_transport(repoe="3.28.2.0", patch="3.29.0")
    clock.advance(7 * 3600)
    check_upstream(data_client(handler2), ACTIVE, tmp_path, clock.now, alerts)
    assert len(alerts) == 2 and "3.28.2.0" in alerts[1]


def test_upstream_checked_at_most_every_six_hours(tmp_path, clock) -> None:
    handler, seen = upstream_transport()
    check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, Alerts())
    clock.advance(3600)
    result = check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, Alerts())
    assert not result.checked and len(seen) == 3
    result = check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, Alerts(), force=True)
    assert result.checked and len(seen) == 6


def test_one_source_failing_does_not_hide_the_others(tmp_path, clock) -> None:
    handler, _ = upstream_transport(repoe="9.9.9.9", fail=("data.poe.re",))
    alerts = Alerts()
    check_upstream(data_client(handler), ACTIVE, tmp_path, clock.now, alerts)
    status = json.loads((tmp_path / UPSTREAM_NAME).read_text(encoding="utf-8"))
    assert status["sources"]["poere"]["error"] and not status["sources"]["poere"]["differs"]
    assert status["sources"]["repoe"]["differs"]
    assert len(alerts) == 1 and "poere" not in alerts[0]


def test_no_active_version_counts_as_different(tmp_path, clock) -> None:
    handler, _ = upstream_transport()
    alerts = Alerts()
    check_upstream(data_client(handler), {}, tmp_path, clock.now, alerts)
    assert len(alerts) == 1 and "active none" in alerts[0]


# ---- one pass ----------------------------------------------------------------------------------


@pytest.mark.db
def test_run_monitor_end_to_end(tmp_path, pg_session, store, clock) -> None:
    pg_session.add(League(id="Covens", realm="pc", is_current=True, first_seen=clock.now))
    pg_session.add(DataVersion(source="repoe", version="3.28.0.5", status="active", files=[]))
    pg_session.commit()

    @contextmanager
    def factory():
        yield pg_session

    server = Counting(standard_leagues("Dunes", "2026-12-20T20:00:00Z"))
    handler, _ = upstream_transport(repoe="3.28.1.0")
    alerts = Alerts()
    outcome = run_monitor(
        client=make_client(store, clock, server),
        session_factory=factory,
        data_dir=tmp_path,
        data_client_factory=data_client(handler),
        alert=alerts,
        clock=lambda: clock.now,
    )
    assert outcome.new_league["league_id"] == "Dunes"
    assert outcome.upstream_checked and outcome.refused is None
    assert len(alerts) == 2  # new league + upstream
    assert len(server.requests) == 1


@pytest.mark.db
def test_run_monitor_refusal_is_reported_and_upstream_still_runs(
    tmp_path, pg_session, store, clock
) -> None:
    store.set_hard_stop("test", clock.now)

    @contextmanager
    def factory():
        yield pg_session

    handler, seen = upstream_transport()
    outcome = run_monitor(
        client=make_client(store, clock, Counting()),
        session_factory=factory,
        data_dir=tmp_path,
        data_client_factory=data_client(handler),
        alert=Alerts(),
        clock=lambda: clock.now,
    )
    assert outcome.refused and "CircuitOpen" in outcome.refused
    assert outcome.upstream_checked and len(seen) == 3


def test_event_league_without_current_flag_is_not_a_new_challenge_league(tmp_path, clock) -> None:
    from backend.crawler.leagues import parse_leagues

    from .ggg_shapes import league

    data = standard_leagues("Covens") + [
        league("Trade Event", start_at="2026-12-20T20:00:00Z", category={"id": "Coven"})
    ]
    alerts = Alerts()
    assert detect_new_league(parse_leagues(data), {"Covens"}, tmp_path, clock.now, alerts) is None
    assert alerts == [] and not (tmp_path / NEW_LEAGUE_NAME).exists()


def test_cache_write_failure_is_only_a_warning(tmp_path, store, clock, monkeypatch) -> None:
    def broken(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(monitor, "_write_json", broken)
    leagues, cached = read_leagues(make_client(store, clock, Counting()), tmp_path, clock.now)
    assert leagues and not cached


def test_bypass_cache_still_goes_through_the_client(tmp_path, store, clock) -> None:
    server = Counting()
    client = make_client(store, clock, server)
    read_leagues(client, tmp_path, clock.now)
    _, cached = read_leagues(client, tmp_path, clock.now, bypass_cache=True)
    assert not cached and len(server.requests) == 2


def test_write_json_leaves_no_temp_files(tmp_path) -> None:
    monitor._write_json(tmp_path / "x.json", {"a": 1})
    monitor._write_json(tmp_path / "x.json", {"a": 2})
    assert [p.name for p in tmp_path.iterdir()] == ["x.json"]
