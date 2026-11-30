import gzip
import hashlib
import json
from contextlib import contextmanager
from datetime import timedelta

import httpx
import pytest

from backend.common.models import Character, League, RawGear
from backend.crawler.errors import RateLimitedError
from backend.crawler.fetcher import ITEMS_URL, PASSIVES_URL, CharacterFetcher
from backend.crawler.ladder import LadderEntry, LadderSnapshot, pull_ladder
from backend.crawler.leagues import LeagueNotCrawlableError

from .ggg_shapes import char_response, json_response, ladder_entry, ladder_page, make_client

pytestmark = pytest.mark.db

ITEMS_BODY = {"items": [{"name": "Sword"}], "character": {"name": "x"}}
TREE_BODY = {"hashes": [1, 2, 3], "items": []}


class Fake:
    """A fake character window with per-character behaviour."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.items_status: dict[str, int] = {}
        self.tree_status: dict[str, int] = {}
        self.default_items = 200
        self.default_tree = 200
        self.raw_items: bytes | None = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        name = req.url.params["character"]
        path = req.url.path
        if path.endswith("get-items"):
            status = self.items_status.get(name, self.default_items)
            body = self.raw_items if self.raw_items is not None else ITEMS_BODY
        else:
            status = self.tree_status.get(name, self.default_tree)
            body = TREE_BODY
        if status != 200:
            return char_response(path, {"error": {"code": status}}, status)
        return char_response(path, body)

    def paths(self) -> list[str]:
        return [r.url.path.rsplit("/", 1)[1] for r in self.requests]

    def names(self) -> list[str]:
        return [r.url.params["character"] for r in self.requests]


@pytest.fixture
def fake() -> Fake:
    return Fake()


def add_chars(session, clock, n, *, league="Covens", start=1, **fields) -> list[LadderEntry]:
    if session.get(League, league) is None:
        session.add(
            League(
                id=league,
                realm="pc",
                is_current=True,
                first_seen=clock.now,
                crawl_allowed_from=clock.now,
            )
        )
        session.flush()
    entries = []
    for i in range(start, start + n):
        cid = f"char{i:05d}"
        session.add(
            Character(
                id=cid,
                league_id=league,
                account_hash="h",
                character_name=f"Hero{i}",
                class_="Witch",
                level=90,
                **fields,
            )
        )
        entries.append(
            LadderEntry(
                character_id=cid,
                character_name=f"Hero{i}",
                class_name="Witch",
                level=90,
                experience=1,
                rank=i,
                is_public=True,
                is_new=True,
                experience_moved=False,
                account_name=f"Acc{i}#0001",
            )
        )
    session.commit()
    return entries


def snapshot(entries, clock) -> LadderSnapshot:
    return LadderSnapshot(league_id="Covens", pulled_at=clock.now, entries=list(entries))


def make_fetcher(pg_session, store, clock, fake, alerts=None, **kw) -> CharacterFetcher:
    sink = alerts if alerts is not None else []

    @contextmanager
    def factory():
        yield pg_session

    return CharacterFetcher(
        client=make_client(store, clock, fake, sink),
        session_factory=factory,
        alert=lambda m, **k: sink.append(m),
        clock=clock,
        **kw,
    )


def test_full_fetch_stores_compressed_bodies_with_sha(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.raw_items = json.dumps(ITEMS_BODY).encode()
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock))
    assert out.stored_full == 1 and out.failures == 0
    assert fake.paths() == ["get-items", "get-passive-skills"]
    req = fake.requests[0]
    assert req.url.params["accountName"] == "Acc1#0001"
    assert req.url.params["character"] == "Hero1" and req.url.params["realm"] == "pc"
    rows = {r.kind: r for r in pg_session.query(RawGear)}
    assert set(rows) == {"items", "passives"}
    assert gzip.decompress(rows["items"].body) == fake.raw_items
    assert rows["items"].sha256 == hashlib.sha256(fake.raw_items).hexdigest()
    assert json.loads(gzip.decompress(rows["passives"].body)) == TREE_BODY
    pg_session.expire_all()
    char = pg_session.get(Character, "char00001")
    assert char.last_fetched == clock.now and char.status == "ok"


def test_one_budget_unit_per_character(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 3)
    f = make_fetcher(pg_session, store, clock, fake)
    f.fetch(snapshot(entries, clock))
    assert (
        store.budget_used(clock.now.date()) == 3
        or store.budget_used(clock.now.date())
        + store.budget_used((clock.now + timedelta(days=1)).date())
        == 3
    )


def test_refetch_replaces_the_latest_row(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    f = make_fetcher(pg_session, store, clock, fake)
    f.fetch(snapshot(entries, clock))
    clock.advance(8 * 86400)
    f.fetch(snapshot(entries, clock))
    assert pg_session.query(RawGear).count() == 2  # still one row per kind
    pg_session.expire_all()
    assert pg_session.get(RawGear, ("char00001", "items")).fetched_at == clock.now


def test_private_character_is_marked_and_never_retried(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 2)
    fake.items_status["Hero1"] = 403
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock))
    assert out.skipped_private == 1 and out.stored_full == 1
    assert "Hero1" in fake.names() and fake.paths().count("get-passive-skills") == 1
    pg_session.expire_all()
    assert pg_session.get(Character, "char00001").status == "skip_private"
    assert pg_session.get(Character, "char00001").last_fetched is None
    fake.requests.clear()
    clock.advance(30 * 86400)
    f.fetch(snapshot(entries, clock))
    assert "Hero1" not in fake.names()


def test_missing_character_is_marked_and_never_retried(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.items_status["Hero1"] = 404
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock))
    assert out.skipped_missing == 1
    pg_session.expire_all()
    assert pg_session.get(Character, "char00001").status == "skip_missing"
    fake.requests.clear()
    assert f.fetch(snapshot(entries, clock)).nothing_to_do
    assert fake.requests == []


def test_fetcher_private_status_survives_the_next_ladder_pull(
    pg_session, store, clock, fake, salt
) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.items_status["Hero1"] = 403
    make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))

    def ladder(req):
        return json_response(ladder_page([ladder_entry(1, cid="char00001", name="Hero1")]))

    client = make_client(store, clock, ladder)
    pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    pg_session.expire_all()
    assert pg_session.get(Character, "char00001").status == "skip_private"


def test_tree_failure_keeps_items_and_retries_only_the_tree(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.tree_status["Hero1"] = 500
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock))
    assert out.tree_failed == 1 and out.stored_full == 0
    assert {r.kind for r in pg_session.query(RawGear)} == {"items"}
    pg_session.expire_all()
    assert pg_session.get(Character, "char00001").last_fetched == clock.now
    used = store.budget_used(clock.now.date())

    fake.requests.clear()
    fake.tree_status.clear()
    clock.advance(86400)  # tree-only retries: at most once per UTC day
    out2 = f.fetch(snapshot(entries, clock))
    assert out2.tree_retried == 1
    assert fake.paths() == ["get-passive-skills"]  # no items request, no budget unit
    assert store.budget_used(clock.now.date()) == 0  # the new day's budget is untouched
    assert used == 1
    assert {r.kind for r in pg_session.query(RawGear)} == {"items", "passives"}
    assert f.fetch(snapshot(entries, clock)).nothing_to_do


def test_five_failures_in_a_row_stop_with_one_alert(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 8)
    fake.default_items = 500
    alerts: list[str] = []
    f = make_fetcher(pg_session, store, clock, fake, alerts)
    out = f.fetch(snapshot(entries, clock))
    assert out.failure_streak_stop and out.failures == 5
    assert len(fake.requests) == 5
    assert len(alerts) == 1 and "in a row" in alerts[0]


def test_a_success_resets_the_failure_streak(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 10)
    for n in (1, 2, 3, 4, 6, 7, 8, 9):
        fake.items_status[f"Hero{n}"] = 500
    alerts: list[str] = []
    f = make_fetcher(pg_session, store, clock, fake, alerts)
    out = f.fetch(snapshot(entries, clock))
    assert not out.failure_streak_stop and out.attempted == 10 and alerts == []


def test_private_answers_count_toward_the_streak(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 7)
    fake.default_items = 403
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.failure_streak_stop and out.skipped_private == 5


def test_non_json_body_is_a_failure(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.raw_items = b"<html>maintenance</html>"
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.failures == 1
    assert pg_session.query(RawGear).count() == 0


def test_budget_exhausted_stops_without_requests(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 3)
    store.budget_consume(clock.now.date(), 1700)
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.budget_exhausted and out.attempted == 0
    assert fake.requests == []
    clock.advance(86400)  # next UTC day
    out2 = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert not out2.budget_exhausted and out2.stored_full == 3


def test_budget_runs_out_mid_run(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 5)
    store.budget_consume(clock.now.date(), 1698)
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.stored_full == 2 and out.budget_exhausted


def test_429_propagates_and_trips_the_breaker(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 3)

    def handler(req):
        fake.requests.append(req)
        return httpx.Response(429, headers={"Retry-After": "90"})

    alerts: list[str] = []

    @contextmanager
    def factory():
        yield pg_session

    f = CharacterFetcher(
        client=make_client(store, clock, handler, alerts),
        session_factory=factory,
        alert=lambda *a, **k: None,
        clock=clock,
    )
    with pytest.raises(RateLimitedError):
        f.fetch(snapshot(entries, clock))
    assert len(fake.requests) == 1 and len(alerts) == 1


def test_deadline_stops_fetching(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 5)
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock), deadline=clock.now + timedelta(seconds=120))
    assert out.deadline_reached and 0 < out.stored_full < 5


def test_only_snapshot_characters_are_fetched(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 3)
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries[:1], clock))
    assert out.stored_full == 1 and set(fake.names()) == {"Hero1"}


def test_private_ladder_entries_are_not_in_the_candidates(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    hidden = LadderEntry(**{**entries[0].__dict__, "is_public": False, "account_name": None})
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot([hidden], clock))
    assert out.nothing_to_do and fake.requests == []


def test_urls_are_the_documented_endpoints() -> None:
    assert ITEMS_URL.endswith("/character-window/get-items")
    assert PASSIVES_URL.endswith("/character-window/get-passive-skills")


def test_fetcher_checks_the_league_before_every_character(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 3)
    f = make_fetcher(pg_session, store, clock, fake)
    original = f._fetch_one

    def end_league_after_first(session, task, outcome):
        result = original(session, task, outcome)
        league = session.get(League, "Covens")
        league.is_current = False  # e.g. another process saw a new league
        session.commit()
        return result

    f._fetch_one = end_league_after_first
    with pytest.raises(LeagueNotCrawlableError):
        f.fetch(snapshot(entries, clock))
    assert fake.names().count("Hero1") == 2 and "Hero2" not in fake.names()


def test_fetcher_refuses_during_the_start_pause(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    pg_session.get(League, "Covens").crawl_allowed_from = clock.now + timedelta(hours=1)
    pg_session.commit()
    with pytest.raises(LeagueNotCrawlableError):
        make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert fake.requests == []


def test_tree_403_and_404_set_the_same_skip_status(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 2)
    fake.tree_status["Hero1"] = 403
    fake.tree_status["Hero2"] = 404
    out = make_fetcher(pg_session, store, clock, fake).fetch(snapshot(entries, clock))
    assert out.skipped_private == 1 and out.skipped_missing == 1
    pg_session.expire_all()
    assert pg_session.get(Character, "char00001").status == "skip_private"
    assert pg_session.get(Character, "char00002").status == "skip_missing"
    assert {r.kind for r in pg_session.query(RawGear)} == {"items"}  # items were kept


def test_tree_only_retry_happens_once_per_utc_day(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 1)
    fake.tree_status["Hero1"] = 500
    f = make_fetcher(pg_session, store, clock, fake)
    f.fetch(snapshot(entries, clock))  # full fetch: items ok, tree fails (attempt 1 today)
    fake.requests.clear()
    clock.advance(60)
    assert f.fetch(snapshot(entries, clock)).nothing_to_do  # no second try today
    assert fake.requests == []
    clock.advance(86400)  # next UTC day
    f.fetch(snapshot(entries, clock))
    assert fake.paths() == ["get-passive-skills"]  # exactly one tree-only retry
    fake.requests.clear()
    f.fetch(snapshot(entries, clock))
    assert fake.requests == []


def test_failing_trees_do_not_starve_full_fetches(pg_session, store, clock, fake) -> None:
    # Five characters have gear but their tree keeps failing; five more are new.
    old = add_chars(pg_session, clock, 5)
    fake.default_tree = 500
    f = make_fetcher(pg_session, store, clock, fake)
    f.fetch(snapshot(old, clock))  # items stored, trees failed (5 failures: the streak stop)
    clock.advance(86400)  # next UTC day: tree-only retries are allowed again
    new = add_chars(pg_session, clock, 5, start=6)
    fake.requests.clear()
    f.fetch(snapshot(old + new, clock))
    pairs = list(zip(fake.paths(), fake.names(), strict=True))
    assert pairs[0] == ("get-items", "Hero6")  # new characters come before the tree retries
    assert [n for p, n in pairs if p == "get-items"] == [
        "Hero6",
        "Hero7",
        "Hero8",
        "Hero9",
        "Hero10",
    ]


def test_max_characters_caps_one_fetch_call(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 5)
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock), max_characters=2)
    assert out.cap_reached and out.attempted == 2 and out.stored_full == 2
    assert len(fake.requests) == 4


def test_no_max_characters_fetches_everything(pg_session, store, clock, fake) -> None:
    entries = add_chars(pg_session, clock, 5)
    f = make_fetcher(pg_session, store, clock, fake)
    out = f.fetch(snapshot(entries, clock))
    assert not out.cap_reached and out.stored_full == 5


def _progress_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith("characters")]


def test_progress_line_every_25_characters_and_at_the_end(
    pg_session, store, clock, fake, caplog
) -> None:
    entries = add_chars(pg_session, clock, 60)
    for i in (3, 4):
        fake.items_status[f"Hero{i}"] = 403
    fake.items_status["Hero5"] = 404
    fake.items_status["Hero6"] = 500
    f = make_fetcher(pg_session, store, clock, fake)
    with caplog.at_level("INFO", logger="backend.crawler.fetcher"):
        f.fetch(snapshot(entries, clock))
    lines = _progress_lines(caplog)
    used = store.budget_used(clock.now.date())
    assert lines == [
        "characters fetched 25 (21 ok / 2 private / 1 missing / 1 failed), "
        "daily budget used 25 of 1700",
        "characters fetched 50 (46 ok / 2 private / 1 missing / 1 failed), "
        "daily budget used 50 of 1700",
        "characters fetched 60 (56 ok / 2 private / 1 missing / 1 failed), "
        f"daily budget used {used} of 1700",
    ]
    assert used == 60


def test_progress_lines_carry_no_ids_or_names(pg_session, store, clock, fake, caplog) -> None:
    entries = add_chars(pg_session, clock, 3)
    f = make_fetcher(pg_session, store, clock, fake)
    with caplog.at_level("INFO", logger="backend.crawler.fetcher"):
        f.fetch(snapshot(entries, clock))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "characters fetched 3 (3 ok / 0 private / 0 missing / 0 failed)" in text
    for marker in ("Hero", "char0", "Acc", "#0001"):
        assert marker not in text
