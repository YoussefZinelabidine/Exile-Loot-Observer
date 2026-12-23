"""Daily-file builder: ``shared/schema/daily.schema.json`` from one complete aggregation run.

Rules (P2-38, P2-39, P3-6, decision P2-35):
- Only nodes shown on their own plus ``all`` are published; full detail stays in the database. A
  skill node whose archetype is not published is re-parented to the nearest published ancestor.
- ``nodeDemand.effective_items`` is ``agg_node_classes.weight_sum`` (W_b, not the Kish size);
  ``nodeDemand.low_data`` is ``agg_node_classes.low_data``.
- A node's mods are every mod with non-zero demand, sorted by demand (ties by stat id), with the
  core flag, ``share`` = the smoothed share ``p_obs``, ``demand_low``, ``effective_obs`` and the
  provisional demand tier.
- Thresholds are all null and ``validated`` is false until a validation run (P5-B1) passed some
  item classes: those carry their own thresholds (``by_item_class``) and ``validated`` is true;
  every other class keeps null thresholds, so the app caps its verdicts at PRICE CHECK.
  ``base_values``, ``special_prices`` and ``currency`` come from the poe.ninja economy data
  (P4-B1) and are empty / absent when there is none.
- Numbers are rounded to keep the file small: shares and demands to 6 decimals, effective sizes to
  2 (the app only compares fits against thresholds, far coarser than that).
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.common.models import AggBuildNode, AggModDemand, AggNodeClass, AggRun
from backend.economy.daily import economy_sections
from backend.economy.store import EconomyData
from backend.snapshot.errors import BuildError

BUDGET_BYTES = 500_000  # daily file budget, compressed (shared/schema/README.md)
STALE_AFTER_DAYS = 3
THRESHOLD_KEYS = (
    "keep_fit",
    "price_check_fit",
    "min_build_accounts",
    "craftable_discount",
    "base_value_min_chaos",
    "base_value_min_ilvl",
)


@dataclass
class RunData:
    """Everything the daily file needs from the database, as plain values."""

    league_id: str
    run_date: date
    status: str
    patch: str | None
    characters_used: int | None
    accounts_used: int | None
    oldest_gear_days: float | None
    ladder_coverage: float | None
    params: dict[str, Any]
    nodes: list[dict[str, Any]]  # agg_build_nodes rows as dicts
    node_classes: list[dict[str, Any]]  # agg_node_classes rows
    mods: list[dict[str, Any]]  # agg_mod_demand rows


def _row(obj: Any, columns: tuple[str, ...]) -> dict[str, Any]:
    return {c: getattr(obj, c) for c in columns}


def load_run(session: Session, run_id: int) -> RunData:
    run = session.get(AggRun, run_id)
    if run is None:
        raise BuildError(f"no aggregation run {run_id}")
    node_cols = tuple(c.name for c in AggBuildNode.__table__.columns)
    class_cols = tuple(c.name for c in AggNodeClass.__table__.columns)
    mod_cols = tuple(c.name for c in AggModDemand.__table__.columns)
    return RunData(
        league_id=run.league_id,
        run_date=run.run_date,
        status=run.status,
        patch=run.patch,
        characters_used=run.characters_used,
        accounts_used=run.accounts_used,
        oldest_gear_days=run.oldest_gear_days,
        ladder_coverage=run.ladder_coverage,
        params=run.params or {},
        nodes=[
            _row(n, node_cols)
            for n in session.scalars(select(AggBuildNode).where(AggBuildNode.run_id == run_id))
        ],
        node_classes=[
            _row(n, class_cols)
            for n in session.scalars(select(AggNodeClass).where(AggNodeClass.run_id == run_id))
        ],
        mods=[
            _row(m, mod_cols)
            for m in session.scalars(
                select(AggModDemand).where(AggModDemand.run_id == run_id, AggModDemand.demand > 0)
            )
        ],
    )


def _ancestor(
    node: dict[str, Any], by_id: dict[str, dict[str, Any]], published: set[str]
) -> str | None:
    """Nearest published ancestor id of a node (``None`` only for ``all``)."""
    parent = node["parent_id"]
    while parent is not None and parent not in published:
        parent = by_id[parent]["parent_id"] if parent in by_id else "all"
    return parent


def build_daily_document(
    run: RunData,
    patch_game_patch: str,
    built_at: datetime | None = None,
    economy: EconomyData | None = None,
    validation: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if run.status != "complete":
        raise BuildError(f"aggregation run is {run.status!r}, not complete")
    if run.patch is not None and run.patch != patch_game_patch:
        raise BuildError(
            f"the run was aggregated for patch {run.patch}, not for the given patch file "
            f"{patch_game_patch}"
        )
    gate = run.params.get("tier_gate")
    if not isinstance(gate, dict) or {"top_fraction", "always_top_tiers"} - set(gate):
        raise BuildError("the run has no tier_gate in its params")
    own_node = run.params.get("min_effective_accounts_own_node")
    core = run.params.get("core")
    core_min = core.get("min_effective_obs") if isinstance(core, dict) else None
    if not isinstance(own_node, int | float) or not isinstance(core_min, int | float):
        raise BuildError(
            "the run has no min_effective_accounts_own_node / core.min_effective_obs in its params"
        )
    by_id = {n["node_id"]: n for n in run.nodes}
    if "all" not in by_id:
        raise BuildError("the run has no 'all' node")
    published = {n["node_id"] for n in run.nodes if n["node_id"] == "all" or n["shown_on_own"]}

    build_nodes: list[dict[str, Any]] = []
    order = {"all": 0, "archetype": 1, "main_skill": 2}
    for node in sorted(
        (n for n in run.nodes if n["node_id"] in published),
        key=lambda n: (order[n["level"]], n["node_id"]),
    ):
        out: dict[str, Any] = {
            "id": node["node_id"],
            "level": node["level"],
            "parent": None if node["node_id"] == "all" else _ancestor(node, by_id, published),
            "label": node["label"],
        }
        if node["defence"]:
            out["defence"] = node["defence"]
        if node["damage"]:
            out["damage"] = node["damage"]
        if node["level"] != "all":
            out["flags"] = list(node["flags"] or [])
        if node["main_skill"]:
            out["main_skill"] = node["main_skill"]
        out.update(
            accounts=node["accounts"],
            effective_accounts=round(node["effective_accounts"], 2),
            shown_on_own=True,
            low_data=bool(node["low_data"]),
        )
        build_nodes.append(out)

    mods_by_cell: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for mod in run.mods:
        if mod["node_id"] in published and mod["demand"] > 0:
            mods_by_cell.setdefault((mod["item_class"], mod["node_id"]), []).append(mod)
    demand: dict[str, dict[str, Any]] = {}
    for cell in sorted(run.node_classes, key=lambda c: (c["item_class"], c["node_id"])):
        if cell["node_id"] not in published:
            continue
        mods = sorted(
            mods_by_cell.get((cell["item_class"], cell["node_id"]), []),
            key=lambda m: (-m["demand"], m["stat_id"]),
        )
        demand.setdefault(cell["item_class"], {})[cell["node_id"]] = {
            "effective_items": round(cell["weight_sum"], 2),
            "low_data": bool(cell["low_data"]),
            "mods": [
                {
                    "stat_id": m["stat_id"],
                    "core": bool(m["core"]),
                    "demand": round(m["demand"], 6),
                    "demand_low": round(m["demand_low"], 6),
                    "share": round(m["p_obs"], 6),
                    "effective_obs": round(m["effective_obs"], 2),
                    "demand_tier": m["demand_tier"],
                }
                for m in mods
            ],
        }

    freshness: dict[str, Any] = {
        "characters_used": run.characters_used or 0,
        "accounts_used": run.accounts_used or 0,
        "oldest_gear_days": round(run.oldest_gear_days or 0.0, 2),
    }
    if run.ladder_coverage is not None:
        freshness["ladder_coverage"] = round(run.ladder_coverage, 4)
    stamp = (built_at or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    document = {
        "schema": "elo.daily",
        "schema_version": 1,
        "league": run.league_id,
        "patch_ref": patch_game_patch,
        "crawl_date": run.run_date.isoformat(),
        "built_at": stamp,
        "validated": False,
        "freshness": freshness,
        "params": {
            "thresholds": {"default": dict.fromkeys(THRESHOLD_KEYS)},
            "tier_gate": {
                "top_fraction": gate["top_fraction"],
                "always_top_tiers": gate["always_top_tiers"],
            },
            "min_effective_accounts_own_node": own_node,
            "core_min_effective_obs": core_min,
            "stale_after_days": STALE_AFTER_DAYS,
        },
        "build_nodes": build_nodes,
        "demand": demand,
        "base_values": [],
        "special_prices": [],
    }
    document.update(economy_sections(economy))  # P4-B1: poe.ninja prices, when there are any
    if validation:  # P5-B1: only classes that passed validation carry thresholds
        document["validated"] = True
        document["params"]["thresholds"]["by_item_class"] = {
            item_class: dict(thresholds) for item_class, thresholds in sorted(validation.items())
        }
    return document
