"""Reproducible snapshot files: compact JSON, gzip level 9, mtime 0 (shared/schema/README.md)."""

import gzip
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

from backend.snapshot.errors import BuildError

PATCH_LIMIT_BYTES = 10_000_000  # the app keeps the live patch and daily file: under 10 MB together
TOTAL_LIMIT_BYTES = 10_000_000


@dataclass(frozen=True)
class BuiltFile:
    name: str  # content-named, e.g. patch-3.30.0.4.3-1a2b3c4d.json.gz (first 8 hex of sha256)
    data: bytes  # the gzip bytes
    sha256: str  # of the compressed bytes (what the manifest lists)
    content_sha256: str  # of the canonical JSON without built_at: equal content, equal hash
    compressed_bytes: int
    uncompressed_bytes: int  # length of the UTF-8 JSON
    document: dict[str, Any]

    def write(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / self.name
        path.write_bytes(self.data)
        return path

    def summary(self) -> str:
        return (
            f"{self.name}: {self.compressed_bytes} bytes compressed, "
            f"{self.uncompressed_bytes} uncompressed, sha256 {self.sha256}"
        )


def compact_json(document: dict[str, Any]) -> bytes:
    return json.dumps(document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def validate(document: dict[str, Any], model: type[BaseModel], what: str) -> None:
    """Validate against the schema (through the pydantic model generated from it)."""
    try:
        model.model_validate(document)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first["loc"])
        raise BuildError(f"{what} is not valid: {where}: {first['msg']}") from exc


def content_hash(document: dict[str, Any]) -> str:
    """Hash of the document without its build time: two builds of the same data are equal."""
    stable = {k: v for k, v in document.items() if k != "built_at"}
    return hashlib.sha256(compact_json(stable)).hexdigest()


def build_file(stem: str, document: dict[str, Any], model: type[BaseModel], what: str) -> BuiltFile:
    """Validate, then encode: the file is only returned when it passes the schema.

    The asset name is ``<stem>-<first 8 hex of the compressed sha256>.json.gz`` (P3-21): the
    same name always means the same bytes, so an upload can never replace a live file.
    """
    validate(document, model, what)
    raw = compact_json(document)
    data = gzip.compress(raw, compresslevel=9, mtime=0)
    digest = hashlib.sha256(data).hexdigest()
    return BuiltFile(
        f"{stem}-{digest[:8]}.json.gz",
        data,
        digest,
        content_hash(document),
        len(data),
        len(raw),
        document,
    )
