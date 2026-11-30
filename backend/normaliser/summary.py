"""One WARNING per run instead of one per unrecognised mod line (decision P3-29).

Holds counts and clean mod text only: no character ids, names or account data.
"""

import logging
from collections import Counter

from backend.normaliser.models import NormalisedItem

TOP_LINES = 10


class UnrecognisedSummary:
    def __init__(self) -> None:
        self.lines_checked = 0
        self.reasons: Counter[str] = Counter()
        self.texts: Counter[str] = Counter()

    def add(self, result: NormalisedItem) -> None:
        self.lines_checked += result.lines_checked
        self.texts.update(result.unrecognised)
        reasons = result.unrecognised_reasons
        if len(reasons) == len(result.unrecognised):
            self.reasons.update(reasons)
        else:  # items built by hand without reasons
            self.reasons.update(["unknown"] * len(result.unrecognised))

    @property
    def unrecognised(self) -> int:
        return sum(self.reasons.values())

    def log(self, logger: logging.Logger, label: str) -> None:
        """WARNING when any line was unrecognised, otherwise an INFO line with the count."""
        if not self.unrecognised:
            logger.info("%s: %d mod lines checked, none unrecognised", label, self.lines_checked)
            return
        per_reason = ", ".join(f"{r}: {n}" for r, n in self.reasons.most_common())
        top = "; ".join(f"{n}x {t!r}" for t, n in self.texts.most_common(TOP_LINES))
        logger.warning(
            "%s: %d mod lines checked, %d unrecognised (%s). Most frequent: %s",
            label,
            self.lines_checked,
            self.unrecognised,
            per_reason,
            top,
        )
