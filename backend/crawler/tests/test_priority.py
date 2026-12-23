from datetime import timedelta

from backend.crawler.ladder import LadderEntry
from backend.crawler.priority import Candidate, prioritise


def entry(n: int, *, new=False, moved=False, rank=None) -> LadderEntry:
    return LadderEntry(
        character_id=f"c{n}",
        character_name=f"Hero{n}",
        class_name="Witch",
        level=90,
        experience=1,
        rank=rank if rank is not None else n,
        is_public=True,
        is_new=new,
        experience_moved=moved,
        account_name=f"Acc{n}",
    )


def cand(n, now, *, age_days=None, status="ok", items_age=None, passives_age=None, **kw):
    last = None if age_days is None else now - timedelta(days=age_days)
    items = None if items_age is None else now - timedelta(days=items_age)
    passives = None if passives_age is None else now - timedelta(days=passives_age)
    return Candidate(entry(n, **kw), status, last, items, passives)


def ids(tasks):
    return [(t.entry.character_id, t.kind) for t in tasks]


def test_priority_order(clock) -> None:
    now = clock.now
    candidates = [
        cand(1, now, age_days=1, moved=True, items_age=1, passives_age=1),  # moved
        cand(2, now, age_days=8, items_age=8, passives_age=8),  # stale (8 d)
        cand(3, now, age_days=None, new=True),  # new
        cand(4, now, age_days=20, items_age=20, passives_age=20),  # overdue
        cand(5, now, age_days=2, items_age=2, passives_age=None),  # tree missing only
        cand(6, now, age_days=3, items_age=3, passives_age=3),  # nothing due
        cand(7, now, age_days=10, items_age=10, passives_age=10),  # stale, older than 2
        cand(8, now, age_days=15, items_age=15, passives_age=15),  # overdue, fresher than 4
    ]
    assert ids(prioritise(candidates, now)) == [
        ("c4", "full"),
        ("c8", "full"),
        ("c3", "full"),
        ("c5", "tree"),
        ("c7", "full"),
        ("c2", "full"),
        ("c1", "full"),
    ]


def test_new_characters_best_rank_first(clock) -> None:
    now = clock.now
    cs = [cand(1, now, new=True, rank=30), cand(2, now, new=True, rank=5)]
    assert ids(prioritise(cs, now)) == [("c2", "full"), ("c1", "full")]


def test_skip_statuses_are_never_fetched(clock) -> None:
    now = clock.now
    cs = [
        cand(1, now, status="skip_private", new=True),
        cand(2, now, status="skip_missing", age_days=30),
    ]
    assert prioritise(cs, now) == []


def test_exact_boundaries(clock) -> None:
    now = clock.now
    seven = cand(1, now, age_days=7, items_age=7, passives_age=7)
    fourteen = cand(2, now, age_days=14, items_age=14, passives_age=14)
    assert prioritise([seven], now) == []  # exactly 7 d is not older than 7 d
    assert ids(prioritise([fourteen], now)) == [("c2", "full")]  # > 7 d, not yet > 14 d


def test_tree_older_than_items_counts_as_missing(clock) -> None:
    now = clock.now
    c = cand(1, now, age_days=1, items_age=1, passives_age=5)
    assert c.tree_missing
    assert ids(prioritise([c], now)) == [("c1", "tree")]


def test_stale_character_with_missing_tree_gets_one_full_task(clock) -> None:
    now = clock.now
    c = cand(1, now, age_days=9, items_age=9, passives_age=None)
    assert ids(prioritise([c], now)) == [("c1", "full")]
