from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest

from backend.common.models import Character, League
from backend.crawler.run import CrawlRunner

from .ggg_shapes import json_response, ladder_entry, ladder_page, make_client, standard_leagues


class Server:
    """A fake GGG: leagues + ladder, with switches for the tests."""

    def __init__(self) -> None:
        self.leagues = standard_leagues("Covens", start_at=None)
        self.requests: list[httpx.Request] = []
        self.fail_ladder_with: int | None = None
        self.hits_429_on_leagues = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.path == "/api/leagues":
            if self.hits_429_on_leagues:
                return httpx.Response(429, headers={"Retry-After": "60"})
            return json_response(self.leagues)
        if self.fail_ladder_with is not None:
            return httpx.Response(self.fail_ladder_with)
        entries = [ladder_entry(r) for r in range(1, 6)]
        return json_response(ladder_page(entries))

    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


@pytest.fixture
def server() -> Server:
    return Server()


def runner(pg_session, store, clock, server, salt, alerts=None, hook=None, **kw) -> CrawlRunner:
    sink = alerts if alerts is not None else []

    @contextmanager
    def session_factory():
        yield pg_session

    return CrawlRunner(
        client=make_client(store, clock, server, sink),
        session_factory=session_factory,
        salt=salt,
        on_snapshot=hook,
        alert=lambda m, **k: sink.append(m),
        clock=clock,
        sleep=clock.sleep,
        **kw,
    )


pytestmark = pytest.mark.db


def test_start_pause_then_pull_and_hook(pg_session, store, clock, server, salt) -> None:
    snapshots = []
    r = runner(pg_session, store, clock, server, salt, hook=snapshots.append)
    first = r.run_cycle()
    assert not first.stop and first.reason == "league start pause"
    assert server.paths() == ["/api/leagues"]  # new league: no ladder request yet
    assert pg_session.query(Character).count() == 0
    clock.advance(48 * 3600)
    second = r.run_cycle()
    assert second.reason == "ok" and second.snapshot is not None
    assert server.paths() == ["/api/leagues", "/api/leagues", "/api/ladders"]
    assert snapshots == [second.snapshot] and len(snapshots[0].entries) == 5
    assert pg_session.query(Character).count() == 5


def test_new_league_stops_old_one_at_once(pg_session, store, clock, server, salt) -> None:
    r = runner(pg_session, store, clock, server, salt)
    r.run_cycle()
    clock.advance(60 * 24 * 3600)
    server.leagues = standard_leagues("Next", start_at=None)
    server.requests.clear()
    result = r.run_cycle()
    assert result.reason == "league start pause"
    assert "/api/ladders" not in server.paths()  # the old league is not crawled any more
    pg_session.expire_all()
    assert not pg_session.get(League, "Covens").is_current
    assert pg_session.get(League, "Next").is_current


def test_pull_first_then_every_3_hours(pg_session, store, clock, server, salt) -> None:
    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    start = clock.now
    r = runner(pg_session, store, clock, server, salt)
    code = r.run_forever(max_cycles=3)
    assert code == 0
    assert server.paths().count("/api/ladders") == 3
    assert server.paths()[:2] == ["/api/leagues", "/api/ladders"]  # ladder pulled first
    assert (clock.now - start) >= timedelta(hours=6)  # two 3 h waits (minus request time)
    assert any(s >= 3600 for s in clock.sleeps)


def test_league_pick_failure_stops_and_alerts(pg_session, store, clock, server, salt) -> None:
    server.leagues = [x for x in standard_leagues() if x["endAt"] is None]
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_forever() == 1
    assert any("League pick failed" in a for a in alerts)
    assert server.paths() == ["/api/leagues"]


def test_refusal_429_stops_the_run_cleanly(pg_session, store, clock, server, salt) -> None:
    server.hits_429_on_leagues = True
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_forever() == 1
    assert len(server.requests) == 1
    assert len(alerts) == 1  # the breaker's alert


def test_breaker_already_open_stops_without_requests(
    pg_session, store, clock, server, salt
) -> None:
    store.trip_breaker(clock.now + timedelta(hours=1), "earlier 429")
    r = runner(pg_session, store, clock, server, salt)
    assert r.run_forever() == 1
    assert server.requests == []


def test_unexpected_status_abandons_the_cycle_but_keeps_running(
    pg_session, store, clock, server, salt
) -> None:
    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    server.fail_ladder_with = 503
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    result = r.run_cycle()
    assert not result.stop and "unexpected" in result.reason
    assert len(alerts) == 1


def test_missing_contact_info_stops(pg_session, store, clock, server, salt) -> None:
    from backend.crawler.http_client import SafeHttpClient

    @contextmanager
    def session_factory():
        yield pg_session

    client = SafeHttpClient.create(
        store,
        clock=clock,
        sleep=clock.sleep,
        version="1",
        contact_email=None,
        project_url=None,
        transport=httpx.MockTransport(server),
        alert=lambda *a, **k: None,
    )
    r = CrawlRunner(
        client=client,
        session_factory=session_factory,
        salt=salt,
        alert=lambda *a, **k: None,
        clock=clock,
        sleep=clock.sleep,
    )
    assert r.run_forever() == 1
    assert server.requests == []


def test_three_unexpected_cycles_in_a_row_stop_the_run(pg_session, store, clock, server, salt):
    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    server.fail_ladder_with = 503
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_forever() == 1
    assert server.paths().count("/api/ladders") == 3
    assert len([a for a in alerts if "Crawler stopped" in a]) == 1


def test_a_good_cycle_resets_the_unexpected_counter(pg_session, store, clock, server, salt):
    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    r = runner(pg_session, store, clock, server, salt)
    server.fail_ladder_with = 503
    r.run_cycle()
    r._unexpected_streak = 2
    server.fail_ladder_with = None
    assert r.run_forever(max_cycles=1) == 0
    assert r._unexpected_streak == 0


def test_fetcher_runs_after_each_pull(pg_session, store, clock, server, salt) -> None:
    from backend.crawler.fetcher import CharacterFetcher

    from .ggg_shapes import char_response

    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    inner = server.__call__

    def handler(req):
        if "character-window" in req.url.path:
            server.requests.append(req)
            return char_response(req.url.path, {"ok": True})
        return inner(req)

    sink: list[str] = []

    @contextmanager
    def factory():
        yield pg_session

    client = make_client(store, clock, handler, sink)
    fetcher = CharacterFetcher(
        client=client, session_factory=factory, clock=clock, alert=lambda *a, **k: None
    )
    r = CrawlRunner(
        client=client,
        session_factory=factory,
        salt=salt,
        fetcher=fetcher,
        alert=lambda *a, **k: None,
        clock=clock,
        sleep=clock.sleep,
    )
    result = r.run_cycle()
    assert result.fetch is not None and result.fetch.stored_full == 5
    paths = server.paths()
    assert paths[:2] == ["/api/leagues", "/api/ladders"]
    assert paths.count("/character-window/get-items") == 5
    assert paths.count("/character-window/get-passive-skills") == 5


def test_mid_league_first_run_pulls_the_ladder_at_once(pg_session, store, clock, server, salt):
    server.leagues = standard_leagues("Covens", start_at="2026-11-01T20:00:00Z")
    r = runner(pg_session, store, clock, server, salt)
    result = r.run_cycle()
    assert result.reason == "ok" and server.paths() == ["/api/leagues", "/api/ladders"]


def _failing_character_runner(pg_session, store, clock, server, salt, alerts):
    from backend.crawler.fetcher import CharacterFetcher

    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now,
        )
    )
    pg_session.commit()
    inner = server.__call__
    state = {"fail": True}

    def handler(req):
        if "character-window" in req.url.path:
            server.requests.append(req)
            if state["fail"]:
                return httpx.Response(500)
            from .ggg_shapes import char_response

            return char_response(req.url.path, {"ok": True})
        return inner(req)

    @contextmanager
    def factory():
        yield pg_session

    client = make_client(store, clock, handler, alerts)
    fetcher = CharacterFetcher(
        client=client, session_factory=factory, clock=clock, alert=lambda *a, **k: None
    )
    runner_ = CrawlRunner(
        client=client,
        session_factory=factory,
        salt=salt,
        fetcher=fetcher,
        alert=lambda m, **k: alerts.append(m),
        clock=clock,
        sleep=clock.sleep,
    )
    return runner_, state


def test_three_fetch_stop_cycles_in_a_row_stop_the_run(pg_session, store, clock, server, salt):
    alerts: list[str] = []
    r, _ = _failing_character_runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_forever() == 1
    assert server.paths().count("/api/ladders") == 3
    assert len([a for a in alerts if "5 failed character requests" in a]) == 1


def test_a_good_fetch_cycle_resets_the_fetch_stop_count(pg_session, store, clock, server, salt):
    alerts: list[str] = []
    r, state = _failing_character_runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_cycle().fetch.failure_streak_stop
    assert r.run_cycle().fetch.failure_streak_stop
    r._fetch_stop_streak = 2
    state["fail"] = False
    result = r.run_cycle()
    assert not result.fetch_stopped
    code = r.run_forever(max_cycles=1)
    assert code == 0 and r._fetch_stop_streak == 0


def test_logs_never_contain_account_names_or_webhook(pg_session, store, clock, server, salt):
    import logging

    from backend.crawler.fetcher import CharacterFetcher
    from backend.crawler.run import configure_logging

    from .ggg_shapes import char_response

    configure_logging("INFO")
    records: list[str] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler_ = Capture(level=logging.DEBUG)
    logging.getLogger().addHandler(handler_)
    try:
        assert logging.getLogger("httpx").level == logging.WARNING
        assert logging.getLogger("httpcore").level == logging.WARNING
        pg_session.add(
            League(
                id="Covens",
                realm="pc",
                is_current=True,
                first_seen=clock.now,
                crawl_allowed_from=clock.now,
            )
        )
        pg_session.commit()
        inner = server.__call__

        def handler(req):
            if "character-window" in req.url.path:
                return char_response(req.url.path, {"ok": True})
            return inner(req)

        @contextmanager
        def factory():
            yield pg_session

        client = make_client(store, clock, handler)
        fetcher = CharacterFetcher(
            client=client, session_factory=factory, clock=clock, alert=lambda *a, **k: None
        )
        r = CrawlRunner(
            client=client,
            session_factory=factory,
            salt=salt,
            fetcher=fetcher,
            alert=lambda *a, **k: None,
            clock=clock,
            sleep=clock.sleep,
        )
        assert r.run_cycle().reason == "ok"
    finally:
        logging.getLogger().removeHandler(handler_)
    text = "\n".join(records)
    assert "accountName" not in text and "Account1#1234" not in text
    assert "discord" not in text.lower()
