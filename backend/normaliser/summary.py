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
        self.not_scored = 0  # lines of items whose class is not scored (cluster jewels)
        self.not_a_mod = 0  # flag lines such as "Implicit Modifiers Cannot Be Changed"

    def add(self, result: NormalisedItem) -> None:
        self.lines_checked += result.lines_checked
        n = len(result.unrecognised)
        reasons = result.unrecognised_reasons
        if len(reasons) != n:  # items built by hand without reasons
            reasons = ["unknown"] * n
        kinds = result.unrecognised_kinds
        if len(kinds) != n:
            kinds = [""] * n
        for text, reason, kind in zip(result.unrecognised, reasons, kinds, strict=True):
            if kind == "not scored":
                self.not_scored += 1
            elif kind == "not a mod":
                self.not_a_mod += 1
            else:
                self.texts[text] += 1
                self.reasons[reason] += 1

    @property
    def unrecognised(self) -> int:
        return sum(self.reasons.values())

    def log(self, logger: logging.Logger, label: str) -> None:
        """WARNING when any line was unrecognised, otherwise an INFO line with the count."""
        skipped = f"{self.not_scored} not scored, {self.not_a_mod} not a mod"
        if not self.unrecognised:
            logger.info(
                "%s: %d mod lines checked (%s), none unrecognised",
                label,
                self.lines_checked,
                skipped,
            )
            return
        per_reason = ", ".join(f"{r}: {n}" for r, n in self.reasons.most_common())
        top = "; ".join(f"{n}x {t!r}" for t, n in self.texts.most_common(TOP_LINES))
        logger.warning(
            "%s: %d mod lines checked (%s), %d unrecognised (%s). Most frequent: %s",
            label,
            self.lines_checked,
            skipped,
            self.unrecognised,
            per_reason,
            top,
        )
