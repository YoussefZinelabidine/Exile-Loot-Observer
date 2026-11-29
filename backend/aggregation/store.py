"""Write an aggregation result into the P2-B1 tables under one ``agg_runs`` row."""

from datetime import UTC, datetime

from sqlalchemy import delete
from sqlalchemy.orm import Session

from backend.aggregation.compute import AggregateResult
from backend.aggregation.params import AggParams
from backend.common.models import (
    AggBaseShare,
    AggBuildNode,
    AggModDemand,
    AggNodeClass,
    AggRun,
)

DERIVED = (AggBuildNode, AggNodeClass, AggBaseShare, AggModDemand)


def clear_derived(session: Session, run: AggRun) -> None:
    """Remove this run's earlier aggregates (a re-run). Raw gear, characters and
    ``character_builds`` are never touched."""
    for model in DERIVED:
        session.execute(delete(model).where(model.run_id == run.id))


def write_result(session: Session, run: AggRun, result: AggregateResult) -> None:
    clear_derived(session, run)
    session.add_all(
        AggBuildNode(
            run_id=run.id,
            node_id=n.node_id,
            level=n.level,
            parent_id=n.parent_id,
            label=n.label,
            defence=n.defence,
            damage=n.damage,
            flags=None if n.level == "all" else [],
            main_skill=n.main_skill,
            characters=n.characters,
            accounts=n.accounts,
            effective_accounts=n.effective_accounts,
            shown_on_own=n.shown_on_own,
            low_data=n.low_data,
        )
        for n in result.nodes
    )
    session.add_all(
        AggNodeClass(
            run_id=run.id,
            item_class=r.item_class,
            node_id=r.node_id,
            items=r.items,
            accounts=r.accounts,
            weight_sum=r.weight_sum,
            effective_items=r.effective_items,
            alpha=r.alpha,
            low_data=r.low_data,
        )
        for r in result.node_classes
    )
    session.add_all(
        AggBaseShare(
            run_id=run.id,
            item_class=r.item_class,
            node_id=r.node_id,
            ilvl_band_min=r.ilvl_band_min,
            ilvl_band_max=r.ilvl_band_max,
            base=r.base,
            share=r.share,
            weight=r.weight,
            items=r.items,
        )
        for r in result.base_shares
    )
    session.add_all(
        AggModDemand(
            run_id=run.id,
            item_class=r.item_class,
            node_id=r.node_id,
            stat_id=r.stat_id,
            items=r.items,
            weight=r.weight,
            effective_obs=r.effective_obs,
            p_obs_raw=r.p_obs_raw,
            p_parent=r.p_parent,
            alpha=r.alpha,
            p_obs=r.p_obs,
            p_exp=r.p_exp,
            lift=r.lift,
            lift_capped=r.lift_capped,
            demand=r.demand,
            demand_low=r.demand_low,
            core=r.core,
            core_rank=r.core_rank,
            demand_tier=r.demand_tier,
        )
        for r in result.mods
    )
    session.flush()


def params_json(
    params: AggParams, result: AggregateResult | None = None, error: str | None = None
) -> dict[str, object]:
    out = params.as_json()
    if result is not None:
        out["alphas"] = {f"{c}|{lvl}": a for (c, lvl), a in sorted(result.alphas.items())}
    if error:
        out["error"] = error
    return out


def finish(session: Session, run: AggRun, status: str) -> None:
    run.status = status
    run.finished_at = datetime.now(UTC)
    session.flush()
