from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from backend.common.models import Character, League, hash_account_name
from backend.crawler.errors import CircuitOpenError, RateLimitedError, UnexpectedResponseError
from backend.crawler.ladder import LadderFormatError, pull_ladder
from backend.crawler.leagues import LeagueNotCrawlableError

from .ggg_shapes import json_response, ladder_entry, ladder_page, make_client

pytestmark = pytest.mark.db


@pytest.fixture
def league_row(pg_session, clock):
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


def pages_handler(total: int, *, private_every: int = 0, requests: list | None = None):
    def handler(req: httpx.Request) -> httpx.Response:
        if requests is not None:
            requests.append(req)
        offset = int(req.url.params["offset"])
        limit = int(req.url.params["limit"])
        entries = [
            ladder_entry(
                rank,
                public=not (private_every and rank % private_every == 0),
            )
            for rank in range(offset + 1, min(offset + limit, total) + 1)
        ]
        return json_response(ladder_page(entries, total))

    return handler


def test_full_75_page_pull(pg_session, league_row, store, clock, salt) -> None:
    requests: list[httpx.Request] = []
    client = make_client(store, clock, pages_handler(15000, private_every=5, requests=requests))
    snap = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert snap.pages == 75 and len(requests) == 75
    assert [r.url.params["offset"] for r in requests][:3] == ["0", "200", "400"]
    assert all(r.url.params["limit"] == "200" and r.url.params["id"] == "Covens" for r in requests)
    assert all(r.url.path == "/api/ladders" for r in requests)
    assert len(snap.entries) == 15000
    assert pg_session.query(Character).count() == 15000
    private = pg_session.query(Character).filter_by(status="skip_private").count()
    assert private == 3000
    assert len(snap.public_entries()) == 12000


def test_stops_at_75_pages_even_if_total_is_larger(pg_session, league_row, store, clock, salt):
    requests: list = []
    client = make_client(store, clock, pages_handler(20000, requests=requests))
    pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert len(requests) == 75


def test_short_ladder_stops_early(pg_session, league_row, store, clock, salt) -> None:
    requests: list = []
    client = make_client(store, clock, pages_handler(250, requests=requests))
    snap = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert len(requests) == 2 and len(snap.entries) == 250


def test_private_entries_and_account_hashing(pg_session, league_row, store, clock, salt) -> None:
    entries = [
        ladder_entry(1, account="Pub#1111"),
        ladder_entry(2, public=False, account="Priv#2222"),
    ]
    client = make_client(store, clock, lambda r: json_response(ladder_page(entries)))
    snap = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    pub = pg_session.get(Character, "char00001")
    priv = pg_session.get(Character, "char00002")
    assert pub.status == "ok" and pub.is_public
    assert priv.status == "skip_private" and not priv.is_public
    assert pub.account_hash == hash_account_name("Pub#1111", salt=salt)
    assert priv.account_hash == hash_account_name("Priv#2222", salt=salt)
    # plain names only in memory, only for public characters
    assert [e.account_name for e in snap.public_entries()] == ["Pub#1111"]
    assert all(e.account_name is None for e in snap.entries if not e.is_public)
    assert "Pub#1111" not in repr(snap)
    # no plain account name in any column
    for c in pg_session.scalars(select(Character)):
        assert "#" not in c.account_hash and "Pub" not in c.account_hash


def test_private_without_account_gets_a_unique_placeholder_hash(
    pg_session, league_row, store, clock, salt
) -> None:
    e1, e2 = ladder_entry(1, public=False), ladder_entry(2, public=False)
    del e1["account"], e2["account"]
    client = make_client(store, clock, lambda r: json_response(ladder_page([e1, e2])))
    pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    hashes = {c.account_hash for c in pg_session.scalars(select(Character))}
    assert len(hashes) == 2


def test_upsert_updates_and_marks_experience_moved(pg_session, league_row, store, clock, salt):
    first = [ladder_entry(1, experience=100, level=90), ladder_entry(2, experience=500)]
    client = make_client(store, clock, lambda r: json_response(ladder_page(first)))
    s1 = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert all(e.is_new and not e.experience_moved for e in s1.entries)

    clock.advance(3 * 3600)
    second = [
        ladder_entry(1, experience=250, level=91, cls="Occultist"),  # moved
        ladder_entry(2, experience=500),  # unchanged
        ladder_entry(3),  # new
    ]
    client2 = make_client(store, clock, lambda r: json_response(ladder_page(second)))
    s2 = pull_ladder(client2, pg_session, "Covens", salt=salt, clock=clock)
    by_id = {e.character_id: e for e in s2.entries}
    assert by_id["char00001"].experience_moved and not by_id["char00001"].is_new
    assert not by_id["char00002"].experience_moved
    assert by_id["char00003"].is_new
    pg_session.expire_all()
    row = pg_session.get(Character, "char00001")
    assert (row.level, row.experience, row.class_, row.ladder_rank) == (91, 250, "Occultist", 1)
    assert row.last_seen_on_ladder == clock.now


def test_character_leaving_the_ladder_is_kept_with_old_last_seen(
    pg_session, league_row, store, clock, salt
) -> None:
    both = [ladder_entry(1), ladder_entry(2)]
    client = make_client(store, clock, lambda r: json_response(ladder_page(both)))
    pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    first_seen_time = clock.now
    clock.advance(3 * 3600)
    only_one = make_client(store, clock, lambda r: json_response(ladder_page([ladder_entry(1)])))
    snap = pull_ladder(only_one, pg_session, "Covens", salt=salt, clock=clock)
    assert [e.character_id for e in snap.entries] == ["char00001"]
    pg_session.expire_all()
    gone = pg_session.get(Character, "char00002")
    assert gone is not None and gone.last_seen_on_ladder == first_seen_time
    assert pg_session.get(Character, "char00001").last_seen_on_ladder == clock.now


def test_private_then_public_again_and_missing_status_is_kept(
    pg_session, league_row, store, clock, salt
) -> None:
    def pull(entries):
        client = make_client(store, clock, lambda r: json_response(ladder_page(entries)))
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
        pg_session.expire_all()

    pull([ladder_entry(1, public=False), ladder_entry(2)])
    assert pg_session.get(Character, "char00001").status == "skip_private"
    pull([ladder_entry(1), ladder_entry(2)])
    assert pg_session.get(Character, "char00001").status == "ok"
    pg_session.get(Character, "char00002").status = "skip_missing"  # set by the fetcher
    pg_session.commit()
    pull([ladder_entry(1), ladder_entry(2)])
    assert pg_session.get(Character, "char00002").status == "skip_missing"


def test_malformed_entries_are_skipped_and_duplicates_ignored(
    pg_session, league_row, store, clock, salt
) -> None:
    entries = [
        ladder_entry(1),
        {"rank": 2, "public": True},  # no character
        {"rank": 3, "character": {"id": "x", "name": "n"}},  # no level/class
        ladder_entry(1),  # duplicate id
        ladder_entry(4),
    ]
    client = make_client(store, clock, lambda r: json_response(ladder_page(entries)))
    snap = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert snap.malformed_entries == 2
    assert [e.character_id for e in snap.entries] == ["char00001", "char00004"]


@pytest.mark.parametrize("body", [[], {"total": 1}, {"entries": "x"}])
def test_bad_page_shape(pg_session, league_row, store, clock, salt, body) -> None:
    client = make_client(store, clock, lambda r: json_response(body))
    with pytest.raises(LadderFormatError):
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)


def test_non_200_page(pg_session, league_row, store, clock, salt) -> None:
    client = make_client(store, clock, lambda r: httpx.Response(503))
    with pytest.raises(UnexpectedResponseError):
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)


def test_429_mid_pull_stops_and_keeps_stored_pages(
    pg_session, league_row, store, clock, salt
) -> None:
    ok = pages_handler(15000)
    calls = []

    def handler(req):
        calls.append(req)
        if len(calls) == 4:
            return httpx.Response(429, headers={"Retry-After": "120"})
        return ok(req)

    alerts: list[str] = []
    client = make_client(store, clock, handler, alerts)
    with pytest.raises(RateLimitedError):
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert pg_session.query(Character).count() == 600  # 3 pages stored
    assert len(alerts) == 1
    with pytest.raises(CircuitOpenError):
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert len(calls) == 4  # nothing sent while the breaker is open


def test_pull_with_postgres_state_store(pg_session, league_row, pg_store, clock, salt) -> None:
    client = make_client(pg_store, clock, pages_handler(400))
    snap = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert len(snap.entries) == 400
    assert len(pg_store.request_times("ladder-view", clock.now - timedelta(days=1))) == 2


def test_pull_refuses_a_league_that_is_not_crawlable(pg_session, store, clock, salt) -> None:
    requests: list = []
    client = make_client(store, clock, pages_handler(10, requests=requests))
    with pytest.raises(LeagueNotCrawlableError):  # unknown league
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    pg_session.add(
        League(
            id="Covens",
            realm="pc",
            is_current=True,
            first_seen=clock.now,
            crawl_allowed_from=clock.now + timedelta(hours=1),
        )
    )
    pg_session.commit()
    with pytest.raises(LeagueNotCrawlableError):  # start pause
        pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert requests == []


def test_private_entry_without_account_keeps_the_stored_hash(
    pg_session, league_row, store, clock, salt
) -> None:
    client = make_client(
        store, clock, lambda r: json_response(ladder_page([ladder_entry(1, account="Real#1")]))
    )
    pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    real = hash_account_name("Real#1", salt=salt)
    nameless = ladder_entry(1, public=False)
    del nameless["account"]
    client2 = make_client(store, clock, lambda r: json_response(ladder_page([nameless])))
    pull_ladder(client2, pg_session, "Covens", salt=salt, clock=clock)
    pg_session.expire_all()
    row = pg_session.get(Character, "char00001")
    assert row.account_hash == real and row.status == "skip_private"
