"""Markdown report of one evaluation (written to ELO_DATA_DIR, not the repository)."""

from datetime import datetime
from typing import Any

from backend.validation import evaluate as ev


def _f(value: Any, digits: int = 3) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def render_report(league: str, game_patch: str, result: ev.Evaluation, now: datetime) -> str:
    lines = [
        f"# Validation report: {league}",
        "",
        f"Made {now:%Y-%m-%d %H:%M} UTC, game patch {game_patch}.",
        "",
    ]
    if not result.enough_data:
        return "\n".join([*lines, f"**{result.reason}.** Nothing was stored.", ""])
    lines += [
        f"- Tune window: {', '.join(d.isoformat() for d in result.tune_days)}",
        f"- Test window: {', '.join(d.isoformat() for d in result.test_days)}",
        f"- Listings: {result.dropped}",
        f"- Missed-value cap {ev.MISSED_CAP:.0%}; X = the class's "
        f"{ev.X_PERCENTILE:.0f}th percentile label of the tune window; "
        f"fixed thresholds {ev.FIXED}.",
        "",
        "| Class | Status | X (c) | keep_fit | price_check_fit | KEEP prec. | Missed | "
        "Spearman | NDCG@20 | Baseline prec. (mods / shares) |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for name, r in sorted(result.classes.items()):
        th = r.thresholds or {}
        base = r.baselines
        lines.append(
            f"| {name} | {r.status} | {_f(r.x_chaos, 1)} | {th.get('keep_fit', '-')} | "
            f"{th.get('price_check_fit', '-')} | {_f(r.test.get('keep_precision'))} | "
            f"{_f(r.test.get('missed_value_rate'))} | {_f(r.test.get('spearman'))} | "
            f"{_f(r.test.get('ndcg_at_20'))} | "
            f"{_f(base.get('mod_count', {}).get('keep_precision'))} / "
            f"{_f(base.get('observed_share_sum', {}).get('keep_precision'))} |"
        )
    lines += ["", "## Why not validated", ""]
    for name, r in sorted(result.classes.items()):
        if r.status != "validated":
            lines.append(f"- **{name}** ({r.status}): {r.reason}")
    lines.append("")
    return "\n".join(lines)
