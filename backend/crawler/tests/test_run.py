from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest

from backend.common.models import Character, League
from backend.crawler.run import CrawlRunner

from .ggg_shapes import (
    json_response,
    ladder_entry,
    ladder_page,
    league,
    make_client,
    standard_leagues,
)


class Server:
    """A fake GGG: leagues + ladder, with switches for the tests."""

    def __init__(self) -> None:
        self.leagues = standard_leagues("Covens", start_at=None)
        self.requests: list[httpx.Request] = []
        self.fail_ladder_with: int | None = None
        self.hits_429_on_leagues = False
        self.ladder_calls = 0
        self.fresh_ranks_each_pull = False

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if req.url.path == "/api/leagues":
            if self.hits_429_on_leagues:
                return httpx.Response(429, headers={"Retry-After": "60"})
            return json_response(self.leagues)
        if self.fail_ladder_with is not None:
            return httpx.Response(self.fail_ladder_with)
        self.ladder_calls += 1
        base = 5 * (self.ladder_calls - 1) if self.fresh_ranks_each_pull else 0
        entries = [ladder_entry(r) for r in range(base + 1, base + 6)]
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
    server.leagues = [x for x in standard_leagues() if x["category"]["id"] == "Standard"]
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    assert r.run_forever() == 1
    assert any("League pick failed" in a for a in alerts)
    assert server.paths() == ["/api/leagues"]


NOT_CURRENT = "is not marked current by GGG; crawling continues"


def test_a_current_league_sends_no_warning(pg_session, store, clock, server, salt) -> None:
    alerts: list[str] = []
    r = runner(pg_session, store, clock, server, salt, alerts)
    r.run_cycle()
    assert not any(NOT_CURRENT in a for a in alerts)


@pytest.mark.parametrize(
    "category", [{"id": "Coven"}, {"id": "Coven", "current": False}, None], ids=lambda c: str(c)
)
def test_a_league_not_marked_current_warns_once_and_carries_on(
    pg_session, store, clock, server, salt, category
) -> None:
    server.leagues = [
        league("Standard", category={"id": "Standard"}),
        league("Covens", category=category, start_at=None),
    ]
    alerts: list[tuple[str, str]] = []

    @contextmanager
    def session_factory():
        yield pg_session

    r = CrawlRunner(
        client=make_client(store, clock, server, []),
        session_factory=session_factory,
        salt=salt,
        alert=lambda m, **k: alerts.append((m, k.get("level", ""))),
        clock=clock,
        sleep=clock.sleep,
    )
    first = r.run_cycle()
    assert not first.stop  # carries on: here into the start pause of a new league
    warnings = [a for a in alerts if NOT_CURRENT in a[0]]
    assert warnings == [(f"League Covens {NOT_CURRENT}", "warning")]
    clock.advance(48 * 3600)
    second = r.run_cycle()
    assert second.reason == "ok" and second.snapshot is not None  # the ladder pull still runs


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


# ---- first-run caps ---------------------------------------------------------------------------


def _capped_runner(pg_session, store, clock, server, salt, **kw):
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

    @contextmanager
    def factory():
        yield pg_session

    client = make_client(store, clock, handler, [])
    fetcher = CharacterFetcher(
        client=client, session_factory=factory, clock=clock, alert=lambda *a, **k: None
    )
    return CrawlRunner(
        client=client,
        session_factory=factory,
        salt=salt,
        fetcher=fetcher,
        alert=lambda *a, **k: None,
        clock=clock,
        sleep=clock.sleep,
        **kw,
    )


def _items_requests(server) -> int:
    return server.paths().count("/character-window/get-items")


def test_cap_reached_mid_snapshot_stops_fetching_and_exits_0(
    pg_session, store, clock, server, salt
) -> None:
    r = _capped_runner(pg_session, store, clock, server, salt, max_characters=3)
    assert r.run_forever() == 0  # no max_cycles: only the cap ends the run
    assert _items_requests(server) == 3
    assert server.paths().count("/character-window/get-passive-skills") == 3
    assert server.paths().count("/api/ladders") == 1


def test_cap_across_two_cycles(pg_session, store, clock, server, salt) -> None:
    server.fresh_ranks_each_pull = True  # a different 5 characters on every pull
    r = _capped_runner(pg_session, store, clock, server, salt, max_characters=7)
    assert r.run_forever() == 0
    assert server.paths().count("/api/ladders") == 2
    assert _items_requests(server) == 7  # 5 in the first cycle, the remaining 2 in the second


def test_cap_exactly_met_by_a_cycle_ends_the_run(pg_session, store, clock, server, salt) -> None:
    r = _capped_runner(pg_session, store, clock, server, salt, max_characters=5)
    assert r.run_forever() == 0
    assert server.paths().count("/api/ladders") == 1 and _items_requests(server) == 5


def test_no_caps_is_unchanged(pg_session, store, clock, server, salt) -> None:
    server.fresh_ranks_each_pull = True
    r = _capped_runner(pg_session, store, clock, server, salt)
    assert r.run_forever(max_cycles=2) == 0
    assert server.paths().count("/api/ladders") == 2
    assert _items_requests(server) == 10


def test_invalid_caps_are_refused(pg_session, store, clock, server, salt) -> None:
    with pytest.raises(ValueError):
        runner(pg_session, store, clock, server, salt, max_characters=0)
    from backend.crawler.run import main

    for argv in (["--max-characters", "0"], ["--max-cycles", "-1"], ["--max-characters", "x"]):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 2


def test_parse_args_defaults_and_values() -> None:
    from backend.crawler.run import parse_args

    none = parse_args([])
    assert none.max_cycles is None and none.max_characters is None
    both = parse_args(["--max-cycles", "1", "--max-characters", "200"])
    assert both.max_cycles == 1 and both.max_characters == 200


# --- exit codes of main -------------------------------------------------------------------------


class _FakeStore:
    closed = False

    def close(self) -> None:
        self.closed = True


def _patch_main(
    monkeypatch,
    tmp_path,
    *,
    runner_result=None,
    runner_raises=None,
    store_raises=None,
    settings_raises=None,
    data_dir="default",
    salt="salt",
    contact_email="a@b.c",
    project_url="https://x",
    client_obj=None,
    runner_script=None,
):
    """Patch everything main builds, so no DB or network is touched."""
    from types import SimpleNamespace

    import backend.common.config as config
    import backend.crawler.pg_store as pg_store
    import backend.crawler.run as run_module

    store = _FakeStore()
    client = client_obj or SimpleNamespace(
        closed=False,
        close=lambda: setattr(client, "closed", True),
        local_stop_active=lambda: None,
    )
    alerts: list[tuple[str, str]] = []
    created = {"clients": 0}

    def get_settings():
        if settings_raises is not None:
            raise settings_raises
        return SimpleNamespace(
            log_level="INFO",
            data_dir=tmp_path if data_dir == "default" else data_dir,
            contact_email=contact_email,
            project_url=project_url,
        )

    def require_salt(settings):
        if salt is None:
            raise RuntimeError("ELO_ACCOUNT_HASH_SALT is not set")
        return salt

    monkeypatch.setattr(config, "get_settings", get_settings)
    monkeypatch.setattr(config, "require_account_hash_salt", require_salt)
    monkeypatch.setattr(run_module, "configure_logging", lambda level: None)

    def from_settings(settings):
        if store_raises is not None:
            raise store_raises
        return store

    def create_client(*a, **k):
        created["clients"] += 1
        return client

    monkeypatch.setattr(pg_store.PostgresStateStore, "from_settings", staticmethod(from_settings))
    monkeypatch.setattr(run_module.SafeHttpClient, "create", create_client)
    monkeypatch.setattr(run_module, "CharacterFetcher", lambda **k: None)

    class FakeRunner:
        def __init__(self, **kw) -> None:
            pass

        def run_forever(self, *, max_cycles=None) -> int:
            if runner_script is not None:
                return runner_script(client)
            if runner_raises is not None:
                raise runner_raises
            return runner_result

    monkeypatch.setattr(run_module, "CrawlRunner", FakeRunner)
    monkeypatch.setattr(
        run_module, "_default_alert", lambda m, *, level="error": alerts.append((m, level))
    )
    return SimpleNamespace(store=store, client=client, alerts=alerts, created=created)


def _marker(tmp_path):
    return tmp_path / "crawler-stopped.txt"


def test_main_returns_the_runner_code(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_result=0)
    assert main([]) == 0
    assert fx.store.closed and fx.client.closed and fx.alerts == []
    assert not _marker(tmp_path).exists()


def test_main_refusal_exits_1_and_writes_the_marker(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_result=1)
    assert main([]) == 1
    assert fx.store.closed and fx.client.closed and fx.alerts == []
    text = _marker(tmp_path).read_text(encoding="utf-8")
    assert "refusal" in text and "UTC" in text


def test_main_ctrl_c_exits_0(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_raises=KeyboardInterrupt())
    assert main([]) == 0
    assert fx.store.closed and fx.client.closed and fx.alerts == []
    assert not _marker(tmp_path).exists()


def test_main_crash_exits_3_with_an_alert_and_no_marker(monkeypatch, tmp_path, caplog) -> None:
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_raises=RuntimeError("boom"))
    assert main([]) == 3
    assert fx.alerts == [("crawler crashed: RuntimeError", "error")]
    assert fx.store.closed and fx.client.closed
    assert "RuntimeError" in caplog.text and "boom" in caplog.text
    assert not _marker(tmp_path).exists()


def test_main_setup_failure_exits_3(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, store_raises=ConnectionError("db down"))
    assert main([]) == 3
    assert fx.alerts == [("crawler crashed: ConnectionError", "error")]
    assert not _marker(tmp_path).exists()


def test_main_refusal_outside_the_cycle_exits_1_with_marker(monkeypatch, tmp_path) -> None:
    from backend.crawler.errors import CrawlerError
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_raises=CrawlerError("refused"))
    assert main([]) == 1
    assert fx.alerts == []
    assert _marker(tmp_path).exists()


def test_main_crash_survives_an_alert_failure(monkeypatch, tmp_path) -> None:
    import backend.crawler.run as run_module
    from backend.crawler.run import main

    _patch_main(monkeypatch, tmp_path, runner_raises=RuntimeError("boom"))

    def broken(message, *, level="error"):
        raise OSError("no network")

    monkeypatch.setattr(run_module, "_default_alert", broken)
    assert main([]) == 3


# --- a refusal hidden behind another exception ---


def _hidden(refusal, outer, *, how):
    """Raise `outer` so that `refusal` is its __context__ (while handling) or __cause__."""
    try:
        try:
            raise refusal
        except type(refusal) as inner:
            if how == "cause":
                raise outer from inner
            raise outer  # noqa: B904 - the implicit __context__ is what this case tests
    except BaseException as exc:
        return exc


@pytest.mark.parametrize("how", ["context", "cause"])
@pytest.mark.parametrize("refusal_name", ["RateLimitedError", "CircuitOpenError"])
def test_main_refusal_behind_another_error_exits_1(monkeypatch, tmp_path, how, refusal_name):
    from sqlalchemy.exc import OperationalError

    import backend.crawler.errors as errors
    from backend.crawler.run import main

    refusal = (
        errors.RateLimitedError(60.0)
        if refusal_name == "RateLimitedError"
        else errors.CircuitOpenError(None)
    )
    outer = OperationalError("ROLLBACK", {}, Exception("connection lost"))
    fx = _patch_main(monkeypatch, tmp_path, runner_raises=_hidden(refusal, outer, how=how))
    assert main([]) == 1
    assert fx.alerts == []
    assert _marker(tmp_path).exists()


def test_main_rollback_failing_while_a_429_propagates(monkeypatch, tmp_path) -> None:
    """The real shape: the session factory's exit raises OperationalError during a 429."""
    from sqlalchemy.exc import OperationalError

    import backend.crawler.run as run_module
    from backend.crawler.errors import RateLimitedError
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_result=0)

    @contextmanager
    def failing_rollback():
        try:
            yield None
        finally:
            raise OperationalError("ROLLBACK", {}, Exception("connection lost"))

    class Boom:
        def __init__(self, **kw) -> None:
            pass

        def run_forever(self, **kw):
            with failing_rollback():
                raise RateLimitedError(60.0)

    monkeypatch.setattr(run_module, "CrawlRunner", Boom)
    assert main([]) == 1
    assert fx.alerts == []
    assert _marker(tmp_path).exists()


def test_find_refusal_handles_cycles_and_misses() -> None:
    from backend.crawler.errors import RateLimitedError
    from backend.crawler.run import _find_refusal

    a, b = RuntimeError("a"), ValueError("b")
    a.__context__ = b
    b.__context__ = a  # a cycle with no refusal in it
    assert _find_refusal(a) is None
    refusal = RateLimitedError(1.0)
    b.__cause__ = refusal
    assert _find_refusal(a) is refusal


# --- the stop marker blocks every start ---


def test_main_is_refused_while_the_marker_exists(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    _marker(tmp_path).write_text("crawler stopped by a refusal\nstopped at x\n", encoding="utf-8")
    fx = _patch_main(monkeypatch, tmp_path, runner_result=0)
    assert main([]) == 1
    assert fx.created["clients"] == 0  # nothing built, so no GGG request
    assert fx.alerts == [
        (
            "crawler start refused: crawler-stopped.txt exists (crawler stopped by a refusal); "
            "delete it after checking the log",
            "error",
        )
    ]
    assert _marker(tmp_path).exists()  # code never deletes it


# --- config errors give 4, a held lock gives 5 ---


@pytest.mark.parametrize(
    ("overrides", "text"),
    [
        ({"data_dir": None}, "ELO_DATA_DIR"),
        ({"salt": None}, "SALT"),
        ({"contact_email": None}, "ELO_CONTACT_EMAIL"),
        ({"project_url": "  "}, "ELO_PROJECT_URL"),
        ({"settings_raises": ValueError("secret value in message")}, "settings are invalid"),
    ],
)
def test_main_config_errors_exit_4_without_marker(monkeypatch, tmp_path, overrides, text):
    from backend.crawler.run import main

    fx = _patch_main(monkeypatch, tmp_path, runner_result=0, **overrides)
    assert main([]) == 4
    assert fx.created["clients"] == 0
    assert len(fx.alerts) == 1 and "not configured" in fx.alerts[0][0] and text in fx.alerts[0][0]
    assert "secret value" not in fx.alerts[0][0]
    assert not _marker(tmp_path).exists()


def test_a_refusal_is_never_mapped_to_4(monkeypatch, tmp_path) -> None:
    from backend.crawler.errors import MissingContactInfoError
    from backend.crawler.run import main

    # Contact info present at start, but a MissingContactInfoError surfaces later: still a refusal.
    _patch_main(monkeypatch, tmp_path, runner_raises=MissingContactInfoError("x"))
    assert main([]) == 1
    assert _marker(tmp_path).exists()


def test_main_exits_5_when_another_crawler_holds_the_lock(monkeypatch, tmp_path) -> None:
    from backend.crawler.guard import SingleInstanceLock
    from backend.crawler.run import main

    other = SingleInstanceLock(tmp_path / "crawler.lock")
    assert other.acquire()
    try:
        fx = _patch_main(monkeypatch, tmp_path, runner_result=0)
        assert main([]) == 5
        assert fx.created["clients"] == 0
        assert fx.alerts == [("another crawler is running", "error")]
        assert not _marker(tmp_path).exists()
    finally:
        other.release()


def test_main_releases_its_lock(monkeypatch, tmp_path) -> None:
    from backend.crawler.guard import SingleInstanceLock
    from backend.crawler.run import main

    _patch_main(monkeypatch, tmp_path, runner_result=0)
    assert main([]) == 0
    again = SingleInstanceLock(tmp_path / "crawler.lock")
    assert again.acquire()
    again.release()


# --- a stop held in memory must survive a crash exit (N1) ---


def _real_client(store, clock, handler):
    from .ggg_shapes import make_client

    return make_client(store, clock, handler)


def _db_failure() -> Exception:
    from sqlalchemy.exc import OperationalError

    return OperationalError("INSERT", {}, Exception("connection lost"))


def _break_breaker_writes(client, monkeypatch) -> None:
    def fail(*a, **k):
        raise _db_failure()

    monkeypatch.setattr(client._breaker, "hard_stop", fail)
    monkeypatch.setattr(client._breaker, "trip", fail)


def test_hard_stop_in_memory_then_db_error_is_a_refusal(monkeypatch, tmp_path, store, clock):
    from backend.crawler.run import main

    client = _real_client(store, clock, lambda req: httpx.Response(200))
    _break_breaker_writes(client, monkeypatch)

    def script(c):
        c._hard_stop_now("policy mismatch")  # the DB write fails inside, and is swallowed
        raise _db_failure()

    fx = _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=script)
    assert main([]) == 1
    assert fx.alerts == []
    text = _marker(tmp_path).read_text(encoding="utf-8")
    assert "(hard stop in memory)" in text and "policy mismatch" not in text


def test_active_429_block_then_db_error_is_a_refusal(monkeypatch, tmp_path, store, clock):
    from backend.crawler.errors import RateLimitedError
    from backend.crawler.leagues import fetch_leagues
    from backend.crawler.run import main

    client = _real_client(
        store, clock, lambda req: httpx.Response(429, headers={"Retry-After": "60"})
    )
    _break_breaker_writes(client, monkeypatch)

    def script(c):
        with pytest.raises(RateLimitedError):
            fetch_leagues(c)
        raise _db_failure()  # raised outside the except: no __context__ link to the 429

    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=script)
    assert main([]) == 1
    assert "(rate block in memory)" in _marker(tmp_path).read_text(encoding="utf-8")


def test_expired_429_block_then_db_error_is_a_crash(monkeypatch, tmp_path, store, clock):
    from backend.crawler.errors import RateLimitedError
    from backend.crawler.leagues import fetch_leagues
    from backend.crawler.run import main

    client = _real_client(
        store, clock, lambda req: httpx.Response(429, headers={"Retry-After": "60"})
    )
    _break_breaker_writes(client, monkeypatch)

    def script(c):
        with pytest.raises(RateLimitedError):
            fetch_leagues(c)
        clock.advance(40 * 24 * 3600)  # beyond any hold
        raise _db_failure()

    fx = _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=script)
    assert main([]) == 3
    assert fx.alerts == [("crawler crashed: OperationalError", "error")]
    assert not _marker(tmp_path).exists()


def test_local_stop_active_reports_nothing_on_a_fresh_client(store, clock) -> None:
    client = _real_client(store, clock, lambda req: httpx.Response(200))
    assert client.local_stop_active() is None


def test_crash_before_the_client_exists_is_still_3(monkeypatch, tmp_path) -> None:
    from backend.crawler.run import main

    _patch_main(monkeypatch, tmp_path, store_raises=ConnectionError("db down"))
    assert main([]) == 3
    assert not _marker(tmp_path).exists()


def test_close_failure_does_not_hide_a_refusal(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    from backend.crawler.run import main

    def bad_close():
        raise _db_failure()

    client = SimpleNamespace(close=bad_close, local_stop_active=lambda: None)
    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_result=1)
    assert main([]) == 1
    assert _marker(tmp_path).exists()


def test_marker_names_the_refusal_class_never_the_message(monkeypatch, tmp_path) -> None:
    from backend.crawler.errors import RateLimitedError
    from backend.crawler.run import main

    _patch_main(monkeypatch, tmp_path, runner_raises=RateLimitedError(5.0, "secret message"))
    assert main([]) == 1
    text = _marker(tmp_path).read_text(encoding="utf-8")
    assert "crawler stopped by a refusal (RateLimitedError)" in text
    assert "secret message" not in text


# --- the marker could not be written (S5) ---


def test_marker_write_failure_is_logged_and_alerted_exit_code_unchanged(
    monkeypatch, tmp_path, caplog
) -> None:
    import builtins
    from pathlib import Path

    import backend.crawler.guard as guard
    from backend.crawler.run import main

    def deny(path, *a, **k):
        if Path(path).name == "crawler-stopped.txt":
            raise PermissionError("denied")
        return builtins.open(path, *a, **k)

    fx = _patch_main(monkeypatch, tmp_path, runner_result=1)
    monkeypatch.setattr(guard, "open", deny, raising=False)
    assert main([]) == 1
    message = "stop marker could not be written: disable the ELO crawler task (PermissionError)"
    assert fx.alerts == [(message, "error")]
    assert message in caplog.text


def test_existing_marker_is_silent(tmp_path, caplog) -> None:
    from backend.crawler.guard import write_stop_marker

    (tmp_path / "crawler-stopped.txt").write_text("first\n", encoding="utf-8")
    sent: list[str] = []
    write_stop_marker(tmp_path, "second", alert=sent.append)
    assert sent == [] and "could not be written" not in caplog.text
    assert (tmp_path / "crawler-stopped.txt").read_text(encoding="utf-8") == "first\n"


def test_exit_0_with_a_stop_in_memory_is_a_refusal(monkeypatch, tmp_path, store, clock):
    from backend.crawler.run import main

    client = _real_client(store, clock, lambda req: httpx.Response(200))
    _break_breaker_writes(client, monkeypatch)

    def script(c):
        c._hard_stop_now("policy mismatch")
        return 0  # e.g. the max-cycles cap was reached

    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=script)
    assert main([]) == 1
    assert "(hard stop in memory)" in _marker(tmp_path).read_text(encoding="utf-8")


def test_ctrl_c_with_a_stop_in_memory_is_a_refusal(monkeypatch, tmp_path, store, clock):
    from backend.crawler.run import main

    client = _real_client(store, clock, lambda req: httpx.Response(200))
    _break_breaker_writes(client, monkeypatch)

    def script(c):
        c._hard_stop_now("policy mismatch")
        raise KeyboardInterrupt

    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=script)
    assert main([]) == 1
    assert "(hard stop in memory)" in _marker(tmp_path).read_text(encoding="utf-8")


def test_exit_0_and_ctrl_c_without_a_stop_stay_0(monkeypatch, tmp_path, store, clock):
    from backend.crawler.run import main

    client = _real_client(store, clock, lambda req: httpx.Response(200))

    def interrupted(c):
        raise KeyboardInterrupt

    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=lambda c: 0)
    assert main([]) == 0
    _patch_main(monkeypatch, tmp_path, client_obj=client, runner_script=interrupted)
    assert main([]) == 0
    assert not _marker(tmp_path).exists()


def _changeover_leagues(clock, new_started_hours_ago):
    from .ggg_shapes import league

    new_start = (clock.now - timedelta(hours=new_started_hours_ago)).isoformat()
    return [
        league("Standard", category={"id": "Standard"}, start_at=None),
        league("Covens", start_at="2026-09-01T20:00:00Z", category={"id": "Coven"}),
        league("Dunes", start_at=new_start),
    ]


def test_changeover_waits_then_switches_to_the_newer_league(
    pg_session, store, clock, server, salt
) -> None:
    r = runner(pg_session, store, clock, server, salt)
    server.leagues = standard_leagues("Covens", start_at="2026-09-01T20:00:00Z")
    assert r.run_cycle().reason == "ok"
    server.leagues = _changeover_leagues(clock, 1)
    server.requests.clear()
    waiting = r.run_cycle()
    assert not waiting.stop and waiting.reason == "league changeover wait"
    assert server.paths() == ["/api/leagues"]  # no ladder or character request while waiting
    clock.advance(48 * 3600)
    server.requests.clear()
    switched = r.run_cycle()
    assert switched.reason == "ok" and "/api/ladders" in server.paths()
    pg_session.expire_all()
    assert pg_session.get(League, "Dunes").is_current
    old = pg_session.get(League, "Covens")
    assert not old.is_current and old.ended_at is not None  # kept, never wiped


def test_changeover_with_equal_start_still_stops(pg_session, store, clock, server, salt) -> None:
    alerts: list[str] = []
    server.leagues = _changeover_leagues(clock, 100)
    server.leagues[2]["startAt"] = server.leagues[1]["startAt"]
    result = runner(pg_session, store, clock, server, salt, alerts).run_cycle()
    assert result.stop and any("League pick failed" in a for a in alerts)


def test_leagues_read_reuses_the_monitor_cache(
    pg_session, store, clock, server, salt, tmp_path
) -> None:
    r = runner(pg_session, store, clock, server, salt, data_dir=tmp_path)
    r.run_cycle()
    clock.advance(48 * 3600)
    r.run_cycle()
    r.run_cycle()
    # first call read the list; the 48 h later one is stale and re-read; the next one is cached
    assert server.paths().count("/api/leagues") == 2


def test_unexpected_ladder_response_bypasses_the_leagues_cache_next_time(
    pg_session, store, clock, server, salt, tmp_path
) -> None:
    server.leagues = standard_leagues("Covens", start_at="2026-09-01T20:00:00Z")
    r = runner(pg_session, store, clock, server, salt, data_dir=tmp_path)
    assert r.run_cycle().reason == "ok"  # reads and caches the list
    server.fail_ladder_with = 500
    assert r.run_cycle().unexpected  # cached list; the ladder fails
    server.fail_ladder_with = None
    server.requests.clear()
    assert r.run_cycle().reason == "ok"
    assert server.paths().count("/api/leagues") == 1  # cache bypassed once
    server.requests.clear()
    r.run_cycle()
    assert server.paths().count("/api/leagues") == 0  # cached again
