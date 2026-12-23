from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from backend.common.models import League
from backend.crawler.errors import UnexpectedResponseError
from backend.crawler.leagues import (
    LeagueChangeoverWait,
    LeagueFormatError,
    LeagueNotCrawlableError,
    LeaguePickError,
    fetch_leagues,
    parse_leagues,
    pick_league,
    require_crawlable,
    sync_leagues,
)

from .ggg_shapes import json_response, league, make_client, standard_leagues


def test_pick_the_softcore_trade_challenge_league() -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens")))
    assert picked.id == "Covens"


def test_category_current_true_is_read() -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens")))
    assert picked.current is True


def test_category_without_current_is_false() -> None:
    data = [league("Covens", category={"id": "Coven"})]
    assert parse_leagues(data)[0].current is False


def test_category_current_false_is_false() -> None:
    data = [league("Covens", category={"id": "Coven", "current": False})]
    assert parse_leagues(data)[0].current is False


def test_missing_category_gives_none() -> None:
    data = [league("Covens", category=None)]
    parsed = parse_leagues(data)
    assert "category" not in data[0] and parsed[0].current is None
    assert pick_league(parsed).id == "Covens"  # the pick itself ignores the category


def test_pick_follows_the_data_not_a_hard_coded_name() -> None:
    assert pick_league(parse_leagues(standard_leagues("Brand New"))).id == "Brand New"


def test_challenge_league_without_end_date_still_counts() -> None:
    data = [x for x in standard_leagues("Covens")]
    for x in data:
        x["endAt"] = None
    assert pick_league(parse_leagues(data)).id == "Covens"


def test_hardmode_rule_excludes_even_without_ruthless_in_the_id() -> None:
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues([league("Gauntlet", rules=("HardMode",))]))


@pytest.mark.parametrize(
    "perm",
    [
        "Standard",
        "Hardcore",
        "SSF Standard",
        "Hardcore SSF",
        "SSF Hardcore",
        "Ruthless",
        "Hardcore Ruthless",
        "SSF Ruthless",
        "SSF Hardcore Ruthless",
    ],
)
def test_permanent_leagues_are_not_picked(perm) -> None:
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues([league(perm, end_at=None)]))


def test_zero_matches_stops() -> None:
    only_permanent = [x for x in standard_leagues() if x["id"] in ("Standard", "Hardcore")]
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues(only_permanent))


def test_several_matches_stop() -> None:
    two = standard_leagues("Covens") + [league("Other Event")]
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues(two))


@pytest.mark.parametrize(
    "rules", [("Hardcore",), ("NoParties",), ("HardMode",), ("Hardcore", "NoParties")]
)
def test_excluded_rules(rules) -> None:
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues([league("Challenge", rules=rules)]))


def test_ruthless_by_name_only_is_excluded() -> None:
    with pytest.raises(LeaguePickError):
        pick_league(parse_leagues([league("Ruthless Covens")]))


@pytest.mark.parametrize("bad", [{}, "x", [1], [{"realm": "pc"}], [{"id": "a", "rules": "x"}]])
def test_malformed_response(bad) -> None:
    with pytest.raises(LeagueFormatError):
        parse_leagues(bad)


def test_fetch_leagues_uses_the_endpoint_and_params(store, clock) -> None:
    seen: list[httpx.Request] = []

    def handler(req):
        seen.append(req)
        return json_response(standard_leagues())

    client = make_client(store, clock, handler)
    assert pick_league(fetch_leagues(client)).id == "Covens"
    assert seen[0].url.path == "/api/leagues"
    assert dict(seen[0].url.params) == {"type": "main", "realm": "pc"}


def test_fetch_leagues_non_200(store, clock) -> None:
    client = make_client(store, clock, lambda r: httpx.Response(500))
    with pytest.raises(UnexpectedResponseError):
        fetch_leagues(client)


def test_fetch_leagues_not_json(store, clock) -> None:
    client = make_client(store, clock, lambda r: httpx.Response(200, text="<html>"))
    with pytest.raises(LeagueFormatError):
        fetch_leagues(client)


# ---- database (elo_test) -----------------------------------------------------------------


@pytest.mark.db
def test_new_league_is_recorded_with_pause(pg_session, clock) -> None:
    alerts: list[str] = []
    picked = pick_league(parse_leagues(standard_leagues("Covens", start_at=None)))
    state = sync_leagues(pg_session, picked, now=clock.now, alert=lambda m, **k: alerts.append(m))
    assert state.is_new and not state.can_crawl
    row = pg_session.get(League, "Covens")
    assert row.is_current and row.first_seen == clock.now
    assert row.crawl_allowed_from == clock.now + timedelta(hours=48)
    assert len(alerts) == 1 and "Covens" in alerts[0]


@pytest.mark.db
def test_pause_ends_after_48_hours(pg_session, clock) -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens", start_at=None)))
    sync_leagues(pg_session, picked, now=clock.now, alert=lambda *a, **k: None)
    later = sync_leagues(
        pg_session, picked, now=clock.now + timedelta(hours=48), alert=lambda *a, **k: None
    )
    assert not later.is_new and later.can_crawl
    just_before = sync_leagues(
        pg_session, picked, now=clock.now + timedelta(hours=47, minutes=59), alert=None
    )
    assert not just_before.can_crawl


@pytest.mark.db
def test_new_league_ends_the_old_one_without_deleting_anything(pg_session, clock) -> None:
    alerts: list[str] = []
    old = pick_league(parse_leagues(standard_leagues("Covens")))
    sync_leagues(pg_session, old, now=clock.now, alert=lambda *a, **k: None)
    new = pick_league(parse_leagues(standard_leagues("Next")))
    state = sync_leagues(
        pg_session,
        new,
        now=clock.now + timedelta(days=90),
        alert=lambda m, **k: alerts.append(m),
    )
    assert state.ended_leagues == ("Covens",)
    rows = {r.id: r for r in pg_session.scalars(select(League))}
    assert not rows["Covens"].is_current
    assert rows["Covens"].ended_at == clock.now + timedelta(days=90)
    assert rows["Next"].is_current
    assert "Covens" in alerts[0] and "Next" in alerts[0]


@pytest.mark.db
def test_an_ended_league_is_never_revived(pg_session, clock) -> None:
    old = pick_league(parse_leagues(standard_leagues("Covens")))
    sync_leagues(pg_session, old, now=clock.now, alert=lambda *a, **k: None)
    sync_leagues(
        pg_session,
        pick_league(parse_leagues(standard_leagues("Next"))),
        now=clock.now + timedelta(days=90),
        alert=lambda *a, **k: None,
    )
    with pytest.raises(LeaguePickError):
        sync_leagues(
            pg_session, old, now=clock.now + timedelta(days=91), alert=lambda *a, **k: None
        )
    pg_session.expire_all()
    assert pg_session.get(League, "Covens").ended_at is not None
    assert not pg_session.get(League, "Covens").is_current
    assert pg_session.get(League, "Next").is_current  # nothing was changed by the refusal


@pytest.mark.db
def test_require_crawlable(pg_session, clock) -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens", start_at=None)))
    with pytest.raises(LeagueNotCrawlableError):  # unknown league
        require_crawlable(pg_session, "Covens", clock.now)
    sync_leagues(pg_session, picked, now=clock.now, alert=lambda *a, **k: None)
    with pytest.raises(LeagueNotCrawlableError):  # start pause
        require_crawlable(pg_session, "Covens", clock.now + timedelta(hours=47))
    require_crawlable(pg_session, "Covens", clock.now + timedelta(hours=48))
    sync_leagues(
        pg_session,
        pick_league(parse_leagues(standard_leagues("Next"))),
        now=clock.now + timedelta(days=90),
        alert=lambda *a, **k: None,
    )
    with pytest.raises(LeagueNotCrawlableError):  # ended / not current
        require_crawlable(pg_session, "Covens", clock.now + timedelta(days=91))


def test_start_at_is_parsed() -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens")))
    assert picked.start_at is not None and picked.start_at.year == 2026
    assert pick_league(parse_leagues(standard_leagues("Covens", start_at=None))).start_at is None
    assert (
        pick_league(parse_leagues(standard_leagues("Covens", start_at="garbage"))).start_at is None
    )


@pytest.mark.db
def test_pause_counts_from_the_official_start(pg_session, clock) -> None:
    start = clock.now - timedelta(hours=10)
    picked = pick_league(
        parse_leagues(standard_leagues("Covens", start_at=start.isoformat().replace("+00:00", "Z")))
    )
    state = sync_leagues(pg_session, picked, now=clock.now, alert=lambda *a, **k: None)
    assert state.crawl_allowed_from == start + timedelta(hours=48)
    assert not state.can_crawl
    assert pg_session.get(League, "Covens").first_seen == clock.now


@pytest.mark.db
def test_deployment_mid_league_crawls_at_once(pg_session, clock) -> None:
    picked = pick_league(parse_leagues(standard_leagues("Covens", start_at="2026-11-01T20:00:00Z")))
    state = sync_leagues(pg_session, picked, now=clock.now, alert=lambda *a, **k: None)
    assert state.is_new and state.can_crawl


def _two(old_start="2026-09-01T20:00:00Z", new_start="2026-12-20T20:00:00Z", old_current=False):
    old_cat = {"id": "Coven", "current": True} if old_current else {"id": "Coven"}
    return parse_leagues(
        [
            league("Standard", category={"id": "Standard"}, start_at=None),
            league("Covens", start_at=old_start, category=old_cat),
            league("Dunes", start_at=new_start),
        ]
    )


NOW_BEFORE = datetime(2026, 12, 21, 12, tzinfo=UTC)
NOW_AFTER = datetime(2026, 12, 22, 21, tzinfo=UTC)


def test_changeover_waits_before_the_new_league_pause_ends() -> None:
    with pytest.raises(LeagueChangeoverWait):
        pick_league(_two(), NOW_BEFORE)


def test_changeover_picks_the_newer_current_league_after_its_pause() -> None:
    assert pick_league(_two(), NOW_AFTER).id == "Dunes"


def test_event_league_never_takes_over() -> None:
    # the older league is the one GGG marks current; the newer (event) league lacks the flag
    from .ggg_shapes import league as mk

    event = parse_leagues(
        [
            mk("Covens", start_at="2026-09-01T20:00:00Z"),
            mk("Trade Event", start_at="2026-12-20T20:00:00Z", category={"id": "Coven"}),
        ]
    )
    with pytest.raises(LeaguePickError):
        pick_league(event, NOW_AFTER)


def test_two_current_leagues_stay_ambiguous() -> None:
    with pytest.raises(LeaguePickError):
        pick_league(_two(old_current=True), NOW_AFTER)


def test_changeover_with_same_start_or_no_start_still_refuses() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    with pytest.raises(LeaguePickError):
        pick_league(_two(new_start="2026-09-01T20:00:00Z"), now)
    with pytest.raises(LeaguePickError):
        pick_league(_two(new_start=None), now)
    with pytest.raises(LeaguePickError):
        pick_league(_two())  # no clock: strict, as before
