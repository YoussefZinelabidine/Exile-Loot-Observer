"""Validate documents against the JSON Schemas in shared/schema/ themselves (decision P3-17).

Draft 2020-12 with format checking (date-time, date), in addition to the generated pydantic models.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "shared" / "schema"


@lru_cache
def _validator(name: str) -> Draft202012Validator:
    schema = json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def schema_errors(document: Any, name: str) -> list[str]:
    """Readable errors of ``document`` against ``shared/schema/<name>.schema.json``."""
    errors = sorted(_validator(name).iter_errors(document), key=lambda e: list(e.absolute_path))
    return [
        f"{'/'.join(str(p) for p in e.absolute_path) or '<root>'}: {e.message[:200]}"
        for e in errors
    ]


def assert_valid(document: Any, name: str) -> None:
    errors = schema_errors(document, name)
    assert not errors, f"{name} schema errors: {errors[:5]}"
