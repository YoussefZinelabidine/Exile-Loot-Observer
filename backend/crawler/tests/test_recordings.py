"""Tests against the sanitised recordings of the first live smoke test (2026-11-29)."""

import gzip
import json
import re
from contextlib import contextmanager

import httpx
import pytest

from backend.common.models import Character, League, RawGear
from backend.crawler.fetcher import ITEMS_URL, PASSIVES_URL, CharacterFetcher
from backend.crawler.ladder import LadderSnapshot, _parse_entry, pull_ladder
from backend.crawler.leagues import LEAGUES_URL, parse_leagues, pick_league
from backend.crawler.rate_limit_headers import (
    RateLimitRule,
    find_active_penalty,
    find_zero_limit,
    has_active_penalty,
    parse_rate_limit_headers,
)

from .ggg_shapes import RECORDINGS_DIR, SYNTHETIC_IDS, make_client, recording

HEX64 = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
NAMES = ("leagues", "ladder-page", "items", "passives")

POLICIES = {
    "leagues": ("ladder-view", "5:5:10,10:10:30,15:10:300"),
    "ladder-page": ("ladder-view", "5:5:10,10:10:30,15:10:300"),
    "items": ("backend-item-request-limit", "30:60:120,90:1800:600,180:7200:3600"),
    "passives": ("backend-character-request-limit", "15:60:120,90:1800:600,180:7200:3600"),
}


# ---- the repository is public: no real ids or names in the recordings ----------------------


def test_recordings_hold_only_synthetic_ids() -> None:
    files = sorted(RECORDINGS_DIR.glob("*.json"))
    assert [f.stem for f in files] == sorted(NAMES)
    for path in files:
        found = set(HEX64.findall(path.read_text(encoding="utf-8")))
        assert found <= SYNTHETIC_IDS, (
            f"{path.name}: real-looking 64-hex id {found - SYNTHETIC_IDS}"
        )


def test_recordings_hold_only_placeholder_names() -> None:
    ladder = recording("ladder-page")["body"]["entries"]
    for n, entry in enumerate(ladder, start=1):
        assert entry["character"]["name"] == f"Char{n}"
        assert entry["account"]["name"] == f"Account{n}#0000"
        assert entry["account"]["challenges"] == {} and entry["account"]["twitch"] == {}
    for name in ("items", "passives"):
        doc = recording(name)
        assert doc["params"] == {
            "accountName": "Account1#0000",
            "character": "Char1",
            "realm": "pc",
        }
    assert recording("items")["body"]["character"]["name"] == "Char1"
    # Blurred details: synthetic experience, fixed level, rotated classes, fixed login time.
    chars = [e["character"] for e in ladder]
    assert [e["rank"] for e in ladder] == [1, 2, 3, 4, 5, 6]
    assert [c["experience"] for c in chars] == [4_000_000_000 - n * 1_000_000 for n in range(1, 7)]
    assert {c["level"] for c in chars} == {98}
    assert [c["class"] for c in chars] == [
        "Necromancer",
        "Juggernaut",
        "Trickster",
        "Inquisitor",
        "Champion",
        "Pathfinder",
    ]
    items_char = recording("items")["body"]["character"]
    assert items_char["lastLoginTime"] == 1_700_000_000
    assert items_char["level"] == 98 and items_char["class"] == chars[0]["class"]
    for path in RECORDINGS_DIR.glob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert all(m == "1700000000" for m in re.findall(r'"lastLoginTime":\s*(\d+)', text)), (
            path.name
        )


def test_every_recording_has_the_recorded_envelope_and_only_rate_limit_headers() -> None:
    for name in NAMES:
        doc = recording(name)
        assert set(doc) == {"url", "params", "status", "headers", "body"}
        assert doc["status"] == 200
        assert all(k.lower().startswith("x-rate-limit-") for k in doc["headers"])


# ---- leagues ---------------------------------------------------------------------------------


def test_recorded_leagues_pick_covens() -> None:
    doc = recording("leagues")
    assert doc["url"] == LEAGUES_URL
    leagues = parse_leagues(doc["body"])
    assert len(leagues) == 16
    assert pick_league(leagues).id == "Covens"


def test_recorded_leagues_have_the_real_quirks() -> None:
    body = recording("leagues")["body"]
    assert all(x["endAt"] is None for x in body)
    assert all("category" in x for x in body)
    leagues = {x.id: x for x in parse_leagues(body)}
    picked = leagues["Covens"]
    assert picked.current is True and picked.start_at is not None and picked.end_at is None
    # The permanent Ruthless leagues have no startAt; permanent ids are all recognised.
    for permanent in ("Solo Self-Found", "Hardcore SSF", "SSF Ruthless", "Hardcore SSF Ruthless"):
        assert leagues[permanent].current is False
    assert leagues["SSF Ruthless"].start_at is None


# ---- ladder ----------------------------------------------------------------------------------


def test_recorded_ladder_private_entries_have_no_public_key() -> None:
    body = recording("ladder-page")["body"]
    assert body["total"] == 15000 and len(body["entries"]) == 6
    assert all(
        set(e) <= {"rank", "dead", "character", "account", "public"} for e in body["entries"]
    )
    private = [e for e in body["entries"] if "public" not in e]
    public = [e for e in body["entries"] if e.get("public") is True]
    assert private and public and len(private) + len(public) == 6
    parsed = [_parse_entry(e) for e in body["entries"]]
    assert all(p is not None for p in parsed)
    assert [p["public"] for p in parsed] == ["public" in e for e in body["entries"]]
    assert all(len(p["id"]) == 64 for p in parsed)


@pytest.mark.db
def test_recorded_ladder_page_is_pulled_and_stored(pg_session, store, clock, salt) -> None:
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
    doc = recording("ladder-page")
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return httpx.Response(200, json=doc["body"], headers=doc["headers"])

    snapshot = pull_ladder(make_client(store, clock, handler), pg_session, "Covens", salt=salt)
    # A short page ends the pull even though `total` says 15000.
    assert len(seen) == 1 and snapshot.pages == 1 and snapshot.malformed_entries == 0
    assert len(snapshot.entries) == 6
    statuses = {c.id: c.status for c in pg_session.query(Character)}
    expected = {
        e["character"]["id"]: ("ok" if e.get("public") else "skip_private")
        for e in doc["body"]["entries"]
    }
    assert statuses == expected
    assert len(snapshot.public_entries()) == sum(1 for e in doc["body"]["entries"] if "public" in e)


# ---- fetcher ---------------------------------------------------------------------------------


@pytest.mark.db
def test_fetcher_stores_the_recorded_items_and_passives_bodies(
    pg_session, store, clock, salt
) -> None:
    items, passives = recording("items"), recording("passives")
    assert items["url"] == ITEMS_URL and passives["url"] == PASSIVES_URL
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
    ladder = recording("ladder-page")
    ladder_doc = ladder["body"]

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/ladders":
            return httpx.Response(200, json=ladder_doc, headers=ladder["headers"])
        doc = items if req.url.path.endswith("get-items") else passives
        return httpx.Response(200, json=doc["body"], headers=doc["headers"])

    client = make_client(store, clock, handler)
    snapshot = pull_ladder(client, pg_session, "Covens", salt=salt, clock=clock)
    assert isinstance(snapshot, LadderSnapshot)

    @contextmanager
    def factory():
        yield pg_session

    fetcher = CharacterFetcher(
        client=client, session_factory=factory, alert=lambda *a, **k: None, clock=clock
    )
    outcome = fetcher.fetch(snapshot)
    public = len(snapshot.public_entries())
    assert outcome.stored_full == public and outcome.failures == 0
    rows = pg_session.query(RawGear).all()
    assert len(rows) == 2 * public
    one = next(r for r in rows if r.kind == "items")
    stored = json.loads(gzip.decompress(one.body))
    assert stored == items["body"]
    assert {i["rarity"] for i in stored["items"]} == {"Magic", "Rare", "Unique"}
    assert any(i.get("socketedItems") for i in stored["items"])
    tree = json.loads(gzip.decompress(next(r for r in rows if r.kind == "passives").body))
    assert tree["hashes"] == passives["body"]["hashes"] and len(tree["jewel_data"]) == 1
    assert all(i["inventoryId"] == "PassiveJewels" for i in tree["items"])


def test_recorded_item_and_passive_bodies_have_the_recorded_shape() -> None:
    items = recording("items")["body"]
    assert set(items) == {"character", "items"}
    assert set(items["character"]) == {"class", "lastLoginTime", "league", "level", "name", "realm"}
    assert 0 < len(items["items"]) <= 4
    assert all("frameType" in i and "frameTypeId" in i and "rarity" in i for i in items["items"])
    passives = recording("passives")["body"]
    assert set(passives) == {
        "alternate_ascendancy",
        "ascendancy",
        "character",
        "hashes",
        "hashes_ex",
        "items",
        "jewel_data",
        "mastery_effects",
        "skill_overrides",
    }
    assert isinstance(passives["character"], int) and passives["hashes"]
    assert 0 < len(passives["items"]) <= 4 and len(passives["jewel_data"]) == 1


# ---- rate-limit headers ----------------------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_recorded_rate_limit_headers_parse_with_three_windows(name) -> None:
    policy, limits = POLICIES[name]
    headers = recording(name)["headers"]
    assert headers["x-rate-limit-rules"] == "Ip"
    snap = parse_rate_limit_headers(headers)  # lower-case names, as recorded
    assert snap is not None and snap.policy == policy
    assert list(snap.rules) == ["Ip"]
    pairs = snap.rules["Ip"]
    assert len(pairs) == 3
    expected = [RateLimitRule(*(int(x) for x in t.split(":"))) for t in limits.split(",")]
    assert [p.rule for p in pairs] == expected
    assert not has_active_penalty(snap)
    assert find_active_penalty(headers) is None and find_zero_limit(headers) is None
