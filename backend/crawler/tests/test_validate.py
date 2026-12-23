import ast
import gzip
import json
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import sqlalchemy as sa

from backend.common.models import hash_account_name
from backend.crawler import trade, trade_store, validate
from backend.crawler.constants import (
    POLICY_TRADE_FETCH,
    POLICY_TRADE_SEARCH,
    VALIDATION_NIGHTLY_FETCH_MAX,
    VALIDATION_NIGHTLY_SEARCH_MAX,
)
from backend.crawler.endpoints import resolve_endpoint
from backend.crawler.errors import (
    CircuitOpenError,
    EndpointNotAllowedError,
    RateLimitedError,
)
from backend.crawler.trade import TradeApi, build_search_query, spread_evenly
from backend.crawler.validate import ValidationRunner, in_window

from .ggg_shapes import make_client

H = "https://www.pathofexile.com"
SELLER = "SellerAcc#1234"
SALT = "test-salt"

SEARCH_HEADERS = {
    "X-Rate-Limit-Policy": POLICY_TRADE_SEARCH,
    "X-Rate-Limit-Rules": "Ip",
    "X-Rate-Limit-Ip": "8:10:60,15:60:120,60:300:1800",
    "X-Rate-Limit-Ip-State": "1:10:0,1:60:0,1:300:0",
}
FETCH_HEADERS = {
    "X-Rate-Limit-Policy": POLICY_TRADE_FETCH,
    "X-Rate-Limit-Rules": "Ip",
    "X-Rate-Limit-Ip": "12:4:60,16:12:60",
    "X-Rate-Limit-Ip-State": "1:4:0,1:12:0",
}


def lid(n: int) -> str:
    return f"{n:064x}"


class TradeServer:
    """A fake trade site: every search returns `n_results` ids; fetch returns listings."""

    def __init__(self, n_results: int = 40) -> None:
        self.n_results = n_results
        self.requests: list[tuple[datetime | None, httpx.Request]] = []
        self.search_status = 200
        self.gone: set[str] = set()
        self.clock = None
        self.counter = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append((self.clock.now if self.clock else None, req))
        path = req.url.path
        if path.startswith("/api/trade/search/"):
            if self.search_status != 200:
                return httpx.Response(
                    self.search_status, json={"error": {}}, headers=SEARCH_HEADERS
                )
            self.counter += 1
            base = self.counter * 1000
            ids = [lid(base + i) for i in range(self.n_results)]
            return httpx.Response(
                200,
                json={"id": f"q{self.counter}", "result": ids, "total": 999},
                headers=SEARCH_HEADERS,
            )
        ids = path.rsplit("/", 1)[1].split(",")
        result = [None if i in self.gone else self.entry(i) for i in ids]
        return httpx.Response(200, json={"result": result}, headers=FETCH_HEADERS)

    @staticmethod
    def entry(i: str) -> dict:
        return {
            "id": i,
            "listing": {
                "method": "psapi",
                "indexed": "2026-12-23T22:30:00Z",
                "stash": {"name": "~price 5 chaos", "x": 1, "y": 2},
                "whisper": f"@{SELLER} Hi",
                "account": {"name": SELLER, "lastCharacterName": "Hero", "online": {}},
                "price": {"type": "~price", "amount": 5, "currency": "chaos"},
            },
            "item": {
                "baseType": "Coral Ring",
                "ilvl": 84,
                "rarity": "Rare",
                "identified": True,
                "explicitMods": ["+50 to maximum Life"],
            },
        }

    def kinds(self) -> list[str]:
        return [
            "search" if r.url.path.startswith("/api/trade/search/") else "fetch"
            for _, r in self.requests
        ]


@pytest.fixture
def server(clock) -> TradeServer:
    s = TradeServer()
    s.clock = clock
    return s


class NightClock:
    """Local time = base + fake-clock time elapsed."""

    def __init__(self, clock, base=datetime(2026, 12, 24, 2, 0, tzinfo=UTC)) -> None:
        self._clock, self._t0, self._base = clock, clock.now, base

    def __call__(self) -> datetime:
        return self._base + (self._clock.now - self._t0)


# ---- pure pieces ------------------------------------------------------------------------------


def test_window_boundaries() -> None:
    def at(h, m):
        return datetime(2026, 12, 24, h, m, tzinfo=UTC)

    assert not in_window(at(0, 59))
    assert in_window(at(1, 0)) and in_window(at(5, 59))
    assert not in_window(at(6, 0)) and not in_window(at(12, 0))


def test_spread_evenly_is_positional_and_deterministic() -> None:
    ids = [str(i) for i in range(100)]
    assert spread_evenly(ids, 5) == ["0", "25", "50", "74", "99"]
    assert spread_evenly(ids, 1) == ["50"]
    assert spread_evenly(ids[:3], 10) == ids[:3]
    assert spread_evenly(ids, 5) == spread_evenly(ids, 5)


def test_search_query_shape() -> None:
    q = build_search_query("accessory.ring", 5, 20)
    f = q["query"]["filters"]
    assert q["sort"] == {"price": "asc"}
    assert f["type_filters"]["filters"]["category"] == {"option": "accessory.ring"}
    assert f["type_filters"]["filters"]["rarity"] == {"option": "rare"}
    assert f["misc_filters"]["filters"]["corrupted"] == {"option": "false"}
    assert f["misc_filters"]["filters"]["identified"] == {"option": "true"}
    assert f["trade_filters"]["filters"]["sale_type"] == {"option": "priced"}
    assert f["trade_filters"]["filters"]["indexed"] == {"option": "1day"}
    assert f["trade_filters"]["filters"]["price"] == {"min": 5, "max": 20}  # no "option"
    assert q["query"]["status"] == {"option": "any"}
    assert (
        "max"
        not in build_search_query("x", 500, None)["query"]["filters"]["trade_filters"]["filters"][
            "price"
        ]
    )
    assert [trade.bucket_label(lo, hi) for lo, hi in trade.PRICE_BUCKETS] == [
        "1-5",
        "5-20",
        "20-100",
        "100-500",
        "500+",
    ]


def test_trade_endpoints_in_the_table() -> None:
    assert resolve_endpoint(f"{H}/api/trade/search/Covens", "POST").policy == POLICY_TRADE_SEARCH
    assert resolve_endpoint(f"{H}/api/trade/search/Hardcore%20Covens", "POST")
    ids = ",".join(lid(i) for i in range(10))
    assert resolve_endpoint(f"{H}/api/trade/fetch/{ids}?query=abc").policy == POLICY_TRADE_FETCH


@pytest.mark.parametrize(
    ("url", "method"),
    [
        (f"{H}/api/trade/search/Covens", "GET"),
        (f"{H}/api/trade/fetch/{lid(1)}", "POST"),
        (f"{H}/api/trade/search/", "POST"),
        (f"{H}/api/trade/search/a/b", "POST"),
        (f"{H}/api/trade/search/a%2Fb", "POST"),
        (f"{H}/api/trade/fetch/", "GET"),
        (f"{H}/api/trade/fetch/zzz", "GET"),
        (f"{H}/api/trade/fetch/{','.join(lid(i) for i in range(11))}", "GET"),
        (f"{H}/api/trade/exchange/Covens", "POST"),
        (f"{H}/api/trade/data/stats", "GET"),
    ],
)
def test_other_trade_requests_are_refused(url, method) -> None:
    with pytest.raises(EndpointNotAllowedError):
        resolve_endpoint(url, method)


def test_hard_caps_can_only_be_lowered(store, clock) -> None:
    client = make_client(store, clock, TradeServer())
    with pytest.raises(ValueError):
        TradeApi(client, in_window=lambda: True, max_searches=VALIDATION_NIGHTLY_SEARCH_MAX + 1)
    with pytest.raises(ValueError):
        TradeApi(client, in_window=lambda: True, max_fetches=VALIDATION_NIGHTLY_FETCH_MAX + 1)
    with pytest.raises(ValueError):
        TradeApi(client, in_window=lambda: True, min_gap=1.0)
    with pytest.raises(SystemExit):
        validate.parse_args(["--league", "x", "--max-searches", "301"])
    with pytest.raises(SystemExit):
        validate.parse_args(["--league", "x", "--max-fetches", "1501"])
    with pytest.raises(SystemExit):
        validate.parse_args([])  # --league is required


def test_fetch_takes_at_most_ten_ids(store, clock, server) -> None:
    api = TradeApi(make_client(store, clock, server), in_window=lambda: True, sleep=clock.sleep)
    with pytest.raises(ValueError):
        api.fetch([lid(i) for i in range(11)])
    assert server.requests == []


def test_requests_are_paced_at_least_five_seconds_apart(store, clock, server) -> None:
    api = TradeApi(
        make_client(store, clock, server),
        in_window=lambda: True,
        clock=clock,
        sleep=clock.sleep,
    )
    for _ in range(3):
        api.search("Covens", build_search_query("accessory.ring", 1, 5))
    times = [t for t, _ in server.requests]
    assert all((b - a).total_seconds() >= 5 for a, b in zip(times, times[1:], strict=False))


def test_nothing_is_sent_outside_the_window_or_over_a_cap(store, clock, server) -> None:
    closed = TradeApi(make_client(store, clock, server), in_window=lambda: False)
    with pytest.raises(trade.OutsideWindow):
        closed.search("Covens", {})
    capped = TradeApi(
        make_client(store, clock, server),
        in_window=lambda: True,
        max_searches=1,
        clock=clock,
        sleep=clock.sleep,
    )
    capped.search("Covens", build_search_query("accessory.ring", 1, 5))
    with pytest.raises(trade.CapReached):
        capped.search("Covens", build_search_query("accessory.ring", 1, 5))
    assert len(server.requests) == 1


def test_trade_429_trips_the_shared_breaker(store, clock) -> None:
    def limited(req):
        return httpx.Response(429, headers={**SEARCH_HEADERS, "Retry-After": "120"})

    alerts: list[str] = []
    api = TradeApi(
        make_client(store, clock, limited, alerts), in_window=lambda: True, sleep=clock.sleep
    )
    with pytest.raises(RateLimitedError):
        api.search("Covens", build_search_query("accessory.ring", 1, 5))
    assert store.breaker_state() is not None and alerts
    with pytest.raises(CircuitOpenError):  # every job is held, also the crawler's
        make_client(store, clock, limited).get(f"{H}/api/ladders")


def test_active_penalty_in_trade_headers_is_a_hard_stop(store, clock) -> None:
    def penalised(req):
        headers = {**SEARCH_HEADERS, "X-Rate-Limit-Ip-State": "9:10:60,1:60:0,1:300:0"}
        return httpx.Response(200, json={"id": "q", "result": []}, headers=headers)

    api = TradeApi(
        make_client(store, clock, penalised), in_window=lambda: True, sleep=clock.sleep, clock=clock
    )
    api.search("Covens", build_search_query("accessory.ring", 1, 5))
    assert store.hard_stop_state() is not None
    with pytest.raises(CircuitOpenError):
        api.search("Covens", build_search_query("accessory.ring", 1, 5))


# ---- imports: sampling knows nothing about ELO's mods ----------------------------------------


def test_validation_code_imports_no_scoring_or_aggregation() -> None:
    forbidden = (
        "backend.aggregation",
        "backend.classifier",
        "backend.scoring",
        "backend.economy",
        "backend.importers",
        "backend.snapshot.build",
        "backend.snapshot.daily",
    )
    for name in ("trade.py", "trade_store.py", "validate.py"):
        tree = ast.parse((Path(trade.__file__).parent / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            modules = []
            if isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            elif isinstance(node, ast.Import):
                modules = [a.name for a in node.names]
            for module in modules:
                assert not module.startswith(forbidden), (name, module)


def test_categories_come_from_the_item_class_table() -> None:
    cats = validate.sample_categories()
    keys = [c for _, c in cats]
    assert len(keys) == len(set(keys))  # one search per distinct category
    assert ("Ring", "accessory.ring") in cats
    assert all(c for _, c in cats) and "Cluster Jewel" not in [k for k, _ in cats]


# ---- the run (PostgreSQL) -----------------------------------------------------------------------


@pytest.fixture
def db(pg_session):
    pg_session.execute(sa.text("TRUNCATE trade_listings, validation_nights"))
    pg_session.commit()
    return pg_session


def runner(db, store, clock, server, local, **kw) -> ValidationRunner:
    @contextmanager
    def factory():
        yield db

    kw.setdefault("categories", [("Ring", "accessory.ring")])
    return ValidationRunner(
        client=make_client(store, clock, server),
        session_factory=factory,
        league="Covens",
        salt=SALT,
        alert=lambda m, **k: None,
        clock=clock,
        sleep=clock.sleep,
        local_clock=local,
        **kw,
    )


@pytest.mark.db
def test_full_night_samples_every_bucket_and_stores_listings(db, store, clock, server) -> None:
    out = runner(db, store, clock, server, NightClock(clock), per_bucket=12).run()
    assert out.stopped == "done" and out.searches == 5 and out.fetches == 10  # 2 per bucket
    assert out.new_listings == 5 * 12
    bodies = [json.loads(r.content) for _, r in server.requests if r.method == "POST"]
    assert [
        b["query"]["filters"]["trade_filters"]["filters"]["price"].get("max") for b in bodies
    ] == [
        5,
        20,
        100,
        500,
        None,
    ]
    first_fetch = next(r for _, r in server.requests if r.method == "GET")
    assert len(first_fetch.url.path.rsplit("/", 1)[1].split(",")) == 10
    assert first_fetch.url.params["query"] == "q1"
    # spread evenly over the first search's 40 ids: first, last and the points between
    ids_first_bucket = {
        r["id"]
        for r in db.execute(
            sa.text("SELECT id FROM trade_listings WHERE bucket = '1-5'")
        ).mappings()
    }
    expected = set(spread_evenly([lid(1000 + i) for i in range(40)], 12))
    assert ids_first_bucket == expected
    # the night's counters are saved
    assert trade_store.night_counts(db, NightClock(clock)().date()) == (5, 10)
    # nothing in the clear
    row = db.execute(sa.text("SELECT * FROM trade_listings LIMIT 1")).mappings().one()
    assert row["account_hash"] == hash_account_name("trade:" + SELLER, SALT)
    assert row["item_class"] == "Ring" and row["base_type"] == "Coral Ring" and row["ilvl"] == 84
    assert row["price_amount"] == 5 and row["price_currency"] == "chaos"
    stored = json.loads(gzip.decompress(bytes(row["item"])))
    assert set(stored) == {"item", "listing"} and "account" not in stored["listing"]
    for value in row.values():
        blob = bytes(value) if isinstance(value, memoryview | bytes) else str(value).encode()
        assert b"SellerAcc" not in blob and b"SellerAcc" not in _maybe_gunzip(blob)
    # requests stayed >= 5 s apart per kind
    for kind in ("search", "fetch"):
        times = [t for (t, _), k in zip(server.requests, server.kinds(), strict=True) if k == kind]
        assert all((b - a).total_seconds() >= 5 for a, b in zip(times, times[1:], strict=False))


def _maybe_gunzip(blob: bytes) -> bytes:
    try:
        return gzip.decompress(blob)
    except OSError:
        return b""


@pytest.mark.db
def test_cap_stops_the_run_and_the_second_start_continues_the_count(
    db, store, clock, server
) -> None:
    local = NightClock(clock)
    out = runner(db, store, clock, server, local, per_bucket=1, max_searches=2).run()
    assert out.stopped == "cap" and out.searches == 2
    assert server.kinds().count("search") == 2
    again = runner(db, store, clock, server, local, per_bucket=1, max_searches=2).run()
    assert again.stopped == "cap" and server.kinds().count("search") == 2  # nothing more sent
    # a lowered fetch cap stops the sampling too
    out3 = runner(
        db,
        store,
        clock,
        server,
        NightClock(clock, datetime(2026, 12, 25, 2, 0, tzinfo=UTC)),
        per_bucket=1,
        max_fetches=1,
    ).run()
    assert out3.stopped == "cap" and out3.fetches == 1


@pytest.mark.db
def test_run_stops_at_the_end_of_the_window(db, store, clock, server) -> None:
    local = NightClock(clock, datetime(2026, 12, 24, 5, 59, 50, tzinfo=UTC))
    out = runner(db, store, clock, server, local, per_bucket=1).run()
    assert out.stopped == "window"
    assert 0 < len(server.requests) < 10  # a few requests, then 06:00
    assert not in_window(local())


@pytest.mark.db
def test_nothing_is_sent_when_the_window_is_closed(db, store, clock, server) -> None:
    local = NightClock(clock, datetime(2026, 12, 24, 12, 0, tzinfo=UTC))
    out = runner(db, store, clock, server, local).run()
    assert out.stopped == "window" and server.requests == []


@pytest.mark.db
def test_429_propagates_out_of_the_run(db, store, clock) -> None:
    def limited(req):
        return httpx.Response(429, headers={**SEARCH_HEADERS, "Retry-After": "60"})

    with pytest.raises(RateLimitedError):
        runner(db, store, clock, limited, NightClock(clock)).run()
    assert store.breaker_state() is not None


@pytest.mark.db
def test_five_failures_in_a_row_stop_the_run(db, store, clock, server) -> None:
    server.search_status = 400
    alerts: list[str] = []
    r = runner(db, store, clock, server, NightClock(clock))
    r._alert = lambda m, **k: alerts.append(m)
    out = r.run()
    assert out.stopped == "failures" and out.failures == 5 and alerts
    assert server.kinds().count("search") == 5


@pytest.mark.db
def test_earlier_listings_are_rechecked_and_gone_ones_marked(db, store, clock, server) -> None:
    now = clock.now
    old = now - timedelta(days=2)
    for i in (lid(1), lid(2)):
        db.execute(
            sa.insert(trade_store.trade_listings).values(
                id=i,
                league="Covens",
                item_class="Ring",
                bucket="1-5",
                first_seen=old,
                last_seen=old,
                seen_count=1,
                last_checked=old,
                item=b"x",
                price_amount=5.0,
                price_currency="chaos",
            )
        )
    db.commit()
    server.gone = {lid(2)}
    out = runner(db, store, clock, server, NightClock(clock), categories=[]).run()
    assert out.delisted == 1 and out.seen_again == 1 and out.searches == 0
    rows = {r.id: r for r in db.execute(sa.select(trade_store.trade_listings)).all()}
    assert rows[lid(2)].delisted_at is not None and rows[lid(1)].delisted_at is None
    assert rows[lid(1)].seen_count == 2 and rows[lid(1)].last_seen == now
    fetch = next(r for _, r in server.requests)
    assert "query" not in fetch.url.params


@pytest.mark.db
def test_a_listing_seen_twice_on_one_day_counts_once(db, store, clock, server) -> None:
    local = NightClock(clock)
    runner(
        db, store, clock, server, local, per_bucket=1, categories=[("Ring", "accessory.ring")]
    ).run()
    first = db.execute(sa.text("SELECT count(*), max(seen_count) FROM trade_listings")).one()
    assert first[1] == 1
    # same ids again on the same day (the fake server restarts its counter)
    server.counter = 0
    runner(
        db, store, clock, server, local, per_bucket=1, categories=[("Ring", "accessory.ring")]
    ).run()
    assert db.execute(sa.text("SELECT max(seen_count) FROM trade_listings")).scalar_one() == 1


# ---- the command line ---------------------------------------------------------------------------


def _main_env(tmp_path, monkeypatch):
    from backend.common import config
    from backend.crawler.state import InMemoryStateStore

    settings = SimpleNamespace(
        data_dir=tmp_path, log_level="INFO", contact_email="a@b.c", project_url="https://x.y"
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)
    monkeypatch.setattr(config, "require_account_hash_salt", lambda s: SALT)
    monkeypatch.setattr("backend.crawler.logsetup.configure_logging", lambda level: None)

    class Store(InMemoryStateStore):
        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "backend.crawler.pg_store.PostgresStateStore.from_settings",
        classmethod(lambda c, s: Store()),
    )


def test_main_refuses_outside_the_window_without_a_marker(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    noon = lambda: datetime(2026, 12, 24, 12, 0, tzinfo=UTC)  # noqa: E731
    assert validate.main(["--league", "Covens"], local_clock=noon) == 1
    assert not (tmp_path / "crawler-stopped.txt").exists()
    assert not (tmp_path / "validate.lock").exists()


def test_main_respects_the_stop_marker(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    (tmp_path / "crawler-stopped.txt").write_text("429\nstopped\n", encoding="utf-8")
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731
    ran = []
    monkeypatch.setattr(ValidationRunner, "run", lambda self: ran.append(1))
    assert validate.main(["--league", "Covens"], local_clock=night) == 1
    assert ran == []


def test_main_refusal_writes_the_shared_stop_marker(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731

    def boom(self):
        raise RateLimitedError(60)

    monkeypatch.setattr(ValidationRunner, "run", boom)
    assert validate.main(["--league", "Covens"], local_clock=night) == 1
    assert "RateLimitedError" in (tmp_path / "crawler-stopped.txt").read_text(encoding="utf-8")


def test_main_second_instance_is_refused(tmp_path, monkeypatch) -> None:
    from backend.crawler.guard import SingleInstanceLock

    _main_env(tmp_path, monkeypatch)
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731
    holder = SingleInstanceLock(tmp_path / "validate.lock")
    assert holder.acquire()
    try:
        assert validate.main(["--league", "Covens"], local_clock=night) == 5
    finally:
        holder.release()


def test_main_clean_run_exits_zero(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731
    monkeypatch.setattr(
        ValidationRunner, "run", lambda self: validate.ValidationOutcome(stopped="done")
    )
    assert validate.main(["--league", "Covens"], local_clock=night) == 0
    assert not (tmp_path / "crawler-stopped.txt").exists()


# ---- review fixes ----------------------------------------------------------------------


@pytest.mark.db
def test_two_leagues_on_one_night_share_the_cap(db, store, clock, server) -> None:
    local = NightClock(clock)
    runner(db, store, clock, server, local, per_bucket=1, max_searches=2).run()
    other = runner(db, store, clock, server, local, per_bucket=1, max_searches=2)
    other._league = "Other"
    out = other.run()
    assert out.stopped == "cap" and server.kinds().count("search") == 2


def test_network_errors_become_trade_failures(store, clock) -> None:
    def broken(req):
        raise httpx.ConnectError("down")

    api = TradeApi(
        make_client(store, clock, broken), in_window=lambda: True, sleep=clock.sleep, clock=clock
    )
    with pytest.raises(trade.TradeFailure):
        api.search("Covens", build_search_query("accessory.ring", 1, 5))
    with pytest.raises(trade.TradeFailure):
        api.fetch([lid(1)])


@pytest.mark.db
def test_recheck_failures_share_the_streak_and_stop_at_five(db, store, clock, server) -> None:
    old = clock.now - timedelta(days=1)
    for n in range(60):  # six batches of 10
        db.execute(
            sa.insert(trade_store.trade_listings).values(
                id=lid(n),
                league="Covens",
                item_class="Ring",
                bucket="1-5",
                first_seen=old,
                last_seen=old,
                seen_count=1,
                last_checked=old,
                item=b"x",
            )
        )
    db.commit()

    def failing(req):
        return httpx.Response(500, headers=FETCH_HEADERS)

    r = runner(db, store, clock, failing, NightClock(clock), categories=[])
    alerts: list[str] = []
    r._alert = lambda m, **k: alerts.append(m)
    out = r.run()
    assert out.stopped == "failures" and out.failures == 5 and alerts


@pytest.mark.db
def test_old_listings_are_deleted_at_the_end_of_a_run(db, store, clock, server) -> None:
    ancient = clock.now - timedelta(days=61)
    db.execute(
        sa.insert(trade_store.trade_listings).values(
            id=lid(7),
            league="Covens",
            item_class="Ring",
            bucket="1-5",
            first_seen=ancient,
            last_seen=ancient,
            seen_count=1,
            last_checked=ancient,
            item=b"x",
        )
    )
    db.commit()
    runner(db, store, clock, server, NightClock(clock), categories=[]).run()
    assert db.execute(sa.text("SELECT count(*) FROM trade_listings")).scalar_one() == 0


@pytest.mark.db
def test_purge_league_removes_its_trade_listings(db) -> None:
    from backend.crawler.purge_league import purge_league

    now = datetime(2026, 12, 1, tzinfo=UTC)
    for n, league in enumerate(("Covens", "Covens", "Other")):
        db.execute(
            sa.insert(trade_store.trade_listings).values(
                id=lid(n),
                league=league,
                item_class="Ring",
                bucket="1-5",
                first_seen=now,
                last_seen=now,
                seen_count=1,
                last_checked=now,
                item=b"x",
            )
        )
    db.commit()
    purge_league(db, "Covens")
    assert db.execute(sa.text("SELECT league FROM trade_listings")).scalars().all() == ["Other"]


def test_main_refuses_during_the_league_changeover_pause(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    until = datetime.now(UTC) + timedelta(hours=5)
    (tmp_path / "new-league.json").write_text(
        json.dumps({"league_id": "Dunes", "crawl_not_before": until.isoformat()}), encoding="utf-8"
    )
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731
    ran = []
    monkeypatch.setattr(ValidationRunner, "run", lambda self: ran.append(1))
    assert validate.main(["--league", "Covens"], local_clock=night) == 1
    assert ran == [] and not (tmp_path / "crawler-stopped.txt").exists()


def test_main_writes_the_marker_when_a_stop_is_in_force_after_the_run(
    tmp_path, monkeypatch
) -> None:
    from backend.crawler.http_client import SafeHttpClient

    _main_env(tmp_path, monkeypatch)
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731
    monkeypatch.setattr(
        ValidationRunner, "run", lambda self: validate.ValidationOutcome(stopped="done")
    )
    monkeypatch.setattr(SafeHttpClient, "local_stop_active", lambda self: "hard stop in memory")
    assert validate.main(["--league", "Covens"], local_clock=night) == 1
    assert "hard stop in memory" in (tmp_path / "crawler-stopped.txt").read_text(encoding="utf-8")


def test_main_wrapped_refusal_also_writes_the_marker(tmp_path, monkeypatch) -> None:
    _main_env(tmp_path, monkeypatch)
    night = lambda: datetime(2026, 12, 24, 2, 0, tzinfo=UTC)  # noqa: E731

    def boom(self):
        try:
            raise RateLimitedError(60)
        except RateLimitedError as exc:
            raise RuntimeError("rollback failed") from exc

    monkeypatch.setattr(ValidationRunner, "run", boom)
    assert validate.main(["--league", "Covens"], local_clock=night) == 1
    assert "RateLimitedError" in (tmp_path / "crawler-stopped.txt").read_text(encoding="utf-8")


# ---- sampling context and first price (migration 0007) ---------------------------------------


@pytest.mark.db
def test_bucket_fields_and_first_price_are_set_on_first_sight(db, store, clock, server) -> None:
    runner(db, store, clock, server, NightClock(clock), per_bucket=4).run()
    rows = {r.bucket: r for r in db.execute(sa.select(trade_store.trade_listings)).all()}
    assert set(rows) == {"1-5", "5-20", "20-100", "100-500", "500+"}
    low = next(r for r in rows.values() if r.bucket == "5-20")
    assert (low.bucket_min, low.bucket_max) == (5, 20)
    assert low.bucket_total == 999 and low.bucket_sampled == 4  # the fake search says total 999
    top = rows["500+"]
    assert top.bucket_min == 500 and top.bucket_max is None
    assert low.first_price_amount == 5 and low.first_price_currency == "chaos"


@pytest.mark.db
def test_first_price_and_bucket_survive_a_price_change_and_a_recheck(
    db, store, clock, server
) -> None:
    local = NightClock(clock)
    runner(
        db, store, clock, server, local, per_bucket=1, categories=[("Ring", "accessory.ring")]
    ).run()
    row = db.execute(sa.select(trade_store.trade_listings).limit(1)).one()
    before = (row.bucket, row.bucket_min, row.bucket_max, row.bucket_total, row.bucket_sampled)

    class Repriced(TradeServer):
        def entry(self, i):
            e = super().entry(i)
            e["listing"]["price"] = {"type": "~price", "amount": 50, "currency": "divine"}
            return e

    repriced = Repriced()
    repriced.clock = clock
    clock.advance(86400)
    again = runner(
        db,
        store,
        clock,
        repriced,
        NightClock(clock, datetime(2026, 12, 25, 2, 0, tzinfo=UTC)),
        per_bucket=1,
        categories=[],
    )
    again.run()  # no searches: only the re-check pass touches the stored listing
    after = db.execute(
        sa.select(trade_store.trade_listings).where(trade_store.trade_listings.c.id == row.id)
    ).one()
    assert (after.price_amount, after.price_currency) == (50, "divine")  # current price follows
    assert (after.first_price_amount, after.first_price_currency) == (5, "chaos")
    assert (
        after.bucket,
        after.bucket_min,
        after.bucket_max,
        after.bucket_total,
        after.bucket_sampled,
    ) == before
