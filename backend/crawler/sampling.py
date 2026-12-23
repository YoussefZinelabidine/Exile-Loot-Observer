"""Adaptive sampling (HANDOFF 5.2): which characters the fetcher takes first.

This module only REORDERS (and, for settled builds, postpones) the task list that
`priority.prioritise` produced. It never adds a task, never talks to GGG, never touches the
daily budget, the limiter or the breaker: it imports none of them. The fetcher loop, the
1,700/day maximum and every refusal stay exactly as they are; fewer or equal tasks in a
different order can only lower usage.

Rules (switch: env `ELO_ADAPTIVE_SAMPLING`, default on; off = `prioritise` order unchanged):

* Days 1-2 of crawling a league: the new characters are taken evenly across ascendancy x
  ladder-rank bands (round robin over the strata, best rank first inside a stratum).
* Afterwards, per build node (classifier tables, read-only; `agg_build_nodes`):
  - settled = the largest move of any core mod's share between the last two complete
    aggregation runs is under 2 percentage points (and the node has >= 150 effective accounts);
    settled characters are refreshed every 14 days instead of 7 (their 7-day "stale" and
    "experience moved" tasks are postponed; the 14-day "overdue" promise is untouched);
  - undersampled = under 150 effective accounts;
  - the freed budget goes to undersampled nodes: unseen characters whose ascendancy usually maps
    to such a node (>= 50 % of the classified characters of that ascendancy) go first among the
    new ones, and stale/moved characters of undersampled nodes go before the other stale ones.
* Order: overdue, new boosted, new, tree retries, stale/moved of undersampled nodes, other
  stale/moved. Settled stale/moved ones are left out until they become overdue.
"""

import logging
import os
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.models import (
    AggBuildNode,
    AggModDemand,
    AggRun,
    Character,
    CharacterBuild,
    League,
)
from backend.crawler.priority import Candidate, FetchTask, prioritise

logger = logging.getLogger(__name__)

ENV_FLAG: Final[str] = "ELO_ADAPTIVE_SAMPLING"
EVEN_SAMPLING_DAYS: Final[timedelta] = timedelta(days=2)
SETTLED_MOVE: Final[float] = 0.02  # 2 percentage points (p_obs is a fraction)
UNDERSAMPLED_BELOW: Final[float] = 150.0  # effective accounts
SETTLED_REFRESH: Final[timedelta] = timedelta(days=14)
ASCENDANCY_MIN_CHARACTERS: Final[int] = 20
ASCENDANCY_MIN_SHARE: Final[float] = 0.5
RANK_BANDS: Final[tuple[int, ...]] = (100, 500, 2000)  # upper bounds; above = last band

_OFF_WORDS: Final[frozenset[str]] = frozenset({"0", "false", "no", "off"})


def adaptive_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """`ELO_ADAPTIVE_SAMPLING`: on unless set to 0 / false / no / off."""
    env = os.environ if environ is None else environ
    return env.get(ENV_FLAG, "1").strip().lower() not in _OFF_WORDS


@dataclass(frozen=True)
class SamplingContext:
    """What adaptive sampling knows (all read-only, computed from existing tables)."""

    crawl_started: datetime | None = None  # league.crawl_allowed_from
    char_node: Mapping[str, str] = field(default_factory=dict)  # character id -> node id
    ascendancy_node: Mapping[str, str] = field(default_factory=dict)  # class -> usual node
    settled: frozenset[str] = frozenset()
    undersampled: frozenset[str] = frozenset()

    def in_even_phase(self, now: datetime) -> bool:
        started = self.crawl_started
        return started is not None and started <= now < started + EVEN_SAMPLING_DAYS


def rank_band(rank: int | None) -> int:
    if rank is None:
        return len(RANK_BANDS)
    for i, upper in enumerate(RANK_BANDS):
        if rank <= upper:
            return i
    return len(RANK_BANDS)


def _stratified(tasks: list[FetchTask]) -> list[FetchTask]:
    """Round robin over (rank band, ascendancy) strata; each stratum keeps its incoming order."""
    strata: dict[tuple[int, str], list[FetchTask]] = defaultdict(list)
    for task in tasks:
        strata[(rank_band(task.entry.rank), task.entry.class_name)].append(task)
    queues = [strata[key] for key in sorted(strata)]
    result: list[FetchTask] = []
    for depth in range(max((len(q) for q in queues), default=0)):
        for queue in queues:
            if depth < len(queue):
                result.append(queue[depth])
    return result


def _is_subset_of(result: list[FetchTask], base: list[FetchTask]) -> bool:
    have = Counter((t.entry.character_id, t.kind) for t in base)
    want = Counter((t.entry.character_id, t.kind) for t in result)
    return all(have[key] >= n for key, n in want.items())


def prioritise_adaptive(
    candidates: list[Candidate],
    now: datetime,
    ctx: SamplingContext,
    base: list[FetchTask] | None = None,
) -> list[FetchTask]:
    """`prioritise` order, adapted. The result is always a sub-list (as a multiset) of it.
    `base` is `prioritise(candidates, now)` when the caller already has it."""
    if base is None:
        base = prioritise(candidates, now)
    overdue = [t for t in base if t.bucket == 1]
    new = [t for t in base if t.bucket == 2]
    trees = [t for t in base if t.bucket == 3]
    refresh = [t for t in base if t.bucket in (4, 5)]

    if ctx.in_even_phase(now):
        ordered = overdue + _stratified(new) + trees + refresh
    else:
        boosted: list[FetchTask] = []
        plain_new: list[FetchTask] = []
        for task in new:
            node = ctx.ascendancy_node.get(task.entry.class_name)
            (boosted if node in ctx.undersampled else plain_new).append(task)
        first: list[FetchTask] = []
        rest: list[FetchTask] = []
        for task in refresh:
            node = ctx.char_node.get(task.entry.character_id)
            if node is not None and node in ctx.settled:
                continue  # settled build: refreshed every 14 days, i.e. when overdue
            (first if node is not None and node in ctx.undersampled else rest).append(task)
        ordered = overdue + boosted + plain_new + trees + first + rest

    if not _is_subset_of(ordered, base):  # defensive: sampling can never add work
        logger.error("Adaptive sampling produced extra tasks; using the default order")
        return base
    return ordered


# ---- reading the context from the database ---------------------------------------------------


def _latest_runs(session: Session, league_id: str) -> list[AggRun]:
    return list(
        session.scalars(
            select(AggRun)
            .where(AggRun.league_id == league_id, AggRun.status == "complete")
            .order_by(AggRun.run_date.desc(), AggRun.id.desc())
            .limit(2)
        )
    )


def _core_shares(session: Session, run_id: int) -> dict[tuple[str, str, str], float]:
    rows = session.execute(
        select(
            AggModDemand.node_id, AggModDemand.item_class, AggModDemand.stat_id, AggModDemand.p_obs
        ).where(AggModDemand.run_id == run_id, AggModDemand.core.is_(True))
    )
    return {(r.node_id, r.item_class, r.stat_id): r.p_obs for r in rows}


def settled_nodes(
    new_shares: Mapping[tuple[str, str, str], float],
    old_shares: Mapping[tuple[str, str, str], float],
    nodes_in_both: frozenset[str],
) -> frozenset[str]:
    """Nodes whose core-mod shares moved less than 2 pp between two runs.
    A node with no core mod in either run has nothing to compare and is not settled.

    A mod that is core in only one run counts with share 0 in the other (so it can only make a
    node look less settled)."""
    moves: dict[str, float] = {}
    for key in set(new_shares) | set(old_shares):
        node = key[0]
        if node not in nodes_in_both:
            continue
        moves.setdefault(node, 0.0)
        moves[node] = max(moves[node], abs(new_shares.get(key, 0.0) - old_shares.get(key, 0.0)))
    return frozenset(node for node, move in moves.items() if move < SETTLED_MOVE)


def load_sampling_context(session: Session, league_id: str) -> SamplingContext:
    """Read-only. Without two complete runs there are no settled nodes; without one, no nodes."""
    league = session.get(League, league_id)
    started = league.crawl_allowed_from if league is not None else None
    runs = _latest_runs(session, league_id)
    if not runs:
        return SamplingContext(crawl_started=started)
    newest = runs[0]
    nodes = {
        row.node_id: row.effective_accounts
        for row in session.execute(
            select(AggBuildNode.node_id, AggBuildNode.effective_accounts).where(
                AggBuildNode.run_id == newest.id
            )
        )
    }
    undersampled = frozenset(n for n, eff in nodes.items() if eff < UNDERSAMPLED_BELOW)

    settled: frozenset[str] = frozenset()
    if len(runs) == 2:
        older_nodes = frozenset(
            session.scalars(select(AggBuildNode.node_id).where(AggBuildNode.run_id == runs[1].id))
        )
        both = frozenset(nodes) & older_nodes
        settled = (
            settled_nodes(_core_shares(session, newest.id), _core_shares(session, runs[1].id), both)
            - undersampled
        )

    char_node: dict[str, str] = {}
    by_class: dict[str, Counter[str]] = defaultdict(Counter)
    for row in session.execute(
        select(
            CharacterBuild.character_id,
            CharacterBuild.arch_node_id,
            CharacterBuild.skill_node_id,
            Character.class_,
        )
        .join(Character, Character.id == CharacterBuild.character_id)
        .where(CharacterBuild.run_id == newest.id)
    ):
        node = row.skill_node_id if row.skill_node_id in nodes else row.arch_node_id
        if node not in nodes:
            continue
        char_node[row.character_id] = node
        by_class[row.class_][node] += 1
    ascendancy_node: dict[str, str] = {}
    for cls, counter in by_class.items():
        total = sum(counter.values())
        node, count = counter.most_common(1)[0]
        if total >= ASCENDANCY_MIN_CHARACTERS and count / total >= ASCENDANCY_MIN_SHARE:
            ascendancy_node[cls] = node
    return SamplingContext(started, char_node, ascendancy_node, settled, undersampled)
