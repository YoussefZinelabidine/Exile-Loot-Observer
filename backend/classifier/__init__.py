"""Build classifier (build-order step 7, job P2-B2).

``classify_character`` turns a character's items and passive tree into a two-level build label
(``arch:<defence>-<damage>`` and ``skill:<gem-slug>``); ``store`` writes ``character_builds``;
``report`` writes the week-one hand-review CSV. All tuning lives in ``rules.py``.
"""

from backend.classifier.classify import Build, ClassifierContext, classify_character, defence_type
from backend.classifier.report import review_path, write_review_csv
from backend.classifier.skills import GemIndex
from backend.classifier.store import ensure_agg_run, write_builds
from backend.classifier.tree import TreeIndex

__all__ = [
    "Build",
    "ClassifierContext",
    "GemIndex",
    "TreeIndex",
    "classify_character",
    "defence_type",
    "ensure_agg_run",
    "review_path",
    "write_builds",
    "write_review_csv",
]
