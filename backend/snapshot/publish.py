"""Publish the snapshot files to a GitHub Release (decision P3-16, P3-overview 1 to 4).

One release with the fixed tag ``snapshot`` on the public data repository holds the assets
``manifest.json``, ``patch-<game_patch>-<sha8>.json.gz`` and ``daily-<date>-<sha8>.json.gz``
(content-named, sha8 = first 8 hex of the compressed sha256). The apps read the
manifest first, so it is the single commit point:

1. refuse over-budget files (daily under 500 KB, patch and daily together under 10 MB): the
   previous snapshot stays;
2. upload the new daily file, and the patch file only when its content changed (the previous
   patch entry is carried over otherwise). Data assets are named by content
   (``daily-<date>-<sha8>.json.gz``), so an upload never replaces a file a manifest names;
3. upload the new manifest under a temporary name, delete the old one, rename the new one; if the
   rename fails the old manifest is uploaded again, so a failure never leaves the apps without one;
4. delete superseded assets, keeping the previous generation (what the previous manifest names)
   next to the live one.

Any failure before step 3 leaves the old manifest and the files it names untouched. Transient
GitHub errors (network errors, 429, 5xx) are retried a few times with a short backoff. The token is
only ever sent in the ``Authorization`` header; it is never logged or put into an error message.
"""

import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from backend.common.config import Settings
from backend.common.snapshot_models import Manifest
from backend.importers.http import build_data_user_agent
from backend.snapshot.daily import BUDGET_BYTES
from backend.snapshot.errors import BuildError
from backend.snapshot.files import PATCH_LIMIT_BYTES, TOTAL_LIMIT_BYTES, BuiltFile, validate

logger = logging.getLogger(__name__)

API_URL = "https://api.github.com"
TAG = "snapshot"
MANIFEST_NAME = "manifest.json"
TEMP_MANIFEST_NAME = "manifest.json.tmp"
TRANSIENT_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_RETRY_AFTER_S = 120.0  # never wait longer than this on one Retry-After


class PublishError(Exception):
    """Publishing failed; the previously published manifest is still in place unless stated."""


class PublishRefused(PublishError):
    """A file is over its budget: nothing was uploaded, the previous snapshot stays."""


@dataclass
class PublishResult:
    manifest: dict[str, Any]
    uploaded: list[str] = field(default_factory=list)
    deleted: list[str] = field(default_factory=list)
    carried_patch: bool = False  # the patch entry came from the previous manifest


def make_client(
    settings: Settings, transport: httpx.BaseTransport | None = None
) -> tuple[httpx.Client, str]:
    """An authenticated client and the ``owner/name`` repository from the settings."""
    repo = (settings.data_repo or "").strip()
    token = settings.github_token.get_secret_value() if settings.github_token else ""
    if not repo or "/" not in repo or not token:
        raise PublishError("ELO_DATA_REPO (owner/name) and ELO_GITHUB_TOKEN must both be set")
    agent = build_data_user_agent(
        contact_email=settings.contact_email, project_url=settings.project_url
    )
    client = httpx.Client(
        headers={
            "User-Agent": agent,
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=60.0,
        follow_redirects=True,
        transport=transport,
    )
    return client, repo


class GitHubReleases:
    """The few release calls the publisher needs, with retries on transient errors."""

    def __init__(
        self,
        client: httpx.Client,
        repo: str,
        *,
        attempts: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.client = client
        self.repo = repo
        self.attempts = attempts
        self.sleep = sleep

    def _request(self, method: str, url: str, ok: tuple[int, ...], **kwargs: Any) -> httpx.Response:
        what = f"{method} {httpx.URL(url).path}"  # the path only: no query, no credentials
        last = "no attempt"
        wait_override: float | None = None
        for attempt in range(self.attempts):
            if attempt:
                self.sleep(wait_override if wait_override is not None else 2.0**attempt)
            wait_override = None
            try:
                response = self.client.request(method, url, **kwargs)
            except httpx.TransportError as exc:
                last = type(exc).__name__
                continue
            if response.status_code in ok:
                return response
            if response.status_code not in TRANSIENT_STATUS:
                raise PublishError(f"GitHub {what}: HTTP {response.status_code}")
            last = f"HTTP {response.status_code}"
            retry_after = response.headers.get("retry-after", "")
            if retry_after.isdigit():  # honour the server, within reason
                wait_override = min(float(retry_after), MAX_RETRY_AFTER_S)
        raise PublishError(f"GitHub {what}: gave up after {self.attempts} attempts ({last})")

    def get_or_create_release(self) -> dict[str, Any]:
        found = self._request("GET", f"{API_URL}/repos/{self.repo}/releases/tags/{TAG}", (200, 404))
        if found.status_code == 200:
            return found.json()
        created = self._request(
            "POST",
            f"{API_URL}/repos/{self.repo}/releases",
            (201,),
            json={
                "tag_name": TAG,
                "name": "ELO snapshot",
                "body": "Snapshot files for the ELO app. Replaced on every publish.",
                "draft": False,
                "prerelease": False,
            },
        )
        return created.json()

    def refresh(self, release_id: int) -> dict[str, Any]:
        url = f"{API_URL}/repos/{self.repo}/releases/{release_id}"
        return self._request("GET", url, (200,)).json()

    def download(self, asset_id: int) -> bytes:
        url = f"{API_URL}/repos/{self.repo}/releases/assets/{asset_id}"
        return self._request(
            "GET", url, (200,), headers={"Accept": "application/octet-stream"}
        ).content

    def upload(self, release: dict[str, Any], name: str, data: bytes, content_type: str) -> int:
        base = release["upload_url"].split("{")[0]
        response = self._request(
            "POST", base, (201,), params={"name": name}, content=data,
            headers={"Content-Type": content_type},
        )  # fmt: skip
        return int(response.json()["id"])

    def delete(self, asset_id: int) -> None:
        self._request(
            "DELETE", f"{API_URL}/repos/{self.repo}/releases/assets/{asset_id}", (204, 404)
        )

    def rename(self, asset_id: int, name: str) -> None:
        self._request(
            "PATCH",
            f"{API_URL}/repos/{self.repo}/releases/assets/{asset_id}",
            (200,),
            json={"name": name},
        )


def file_entry(kind: str, built: BuiltFile) -> dict[str, Any]:
    """The manifest entry of a built file."""
    entry: dict[str, Any] = {
        "kind": kind,
        "name": built.name,
        "schema_version": built.document["schema_version"],
        "sha256": built.sha256,
        "bytes": built.compressed_bytes,
        "uncompressed_bytes": built.uncompressed_bytes,
    }
    if kind == "patch":
        entry["game_patch"] = built.document["game_patch"]
    else:
        entry["crawl_date"] = built.document["crawl_date"]
    return entry


def build_manifest(
    league: str,
    daily: dict[str, Any],
    patch: dict[str, Any],
    min_app_version: str | None,
    published_at: datetime | None = None,
) -> dict[str, Any]:
    stamp = (published_at or datetime.now(UTC)).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest: dict[str, Any] = {
        "schema": "elo.manifest",
        "schema_version": 1,
        "published_at": stamp,
        "league": league,
    }
    if min_app_version:
        manifest["min_app_version"] = min_app_version
    manifest["files"] = [patch, daily]
    try:
        validate(manifest, Manifest, "manifest")
    except BuildError as exc:
        raise PublishError(str(exc)) from exc
    return manifest


def _previous_manifest(
    api: GitHubReleases, release: dict[str, Any]
) -> tuple[dict[str, Any] | None, bytes | None, int | None]:
    """``(manifest, raw bytes, asset id)`` of the published manifest, if there is a usable one."""
    asset = next((a for a in release.get("assets", []) if a["name"] == MANIFEST_NAME), None)
    if asset is None:
        return None, None, None
    raw = api.download(asset["id"])
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None, raw, asset["id"]
    return (parsed if isinstance(parsed, dict) else None), raw, asset["id"]


def publish(
    api: GitHubReleases,
    *,
    league: str,
    daily: BuiltFile,
    patch: BuiltFile,
    published_patch_key: str | None,
    min_app_version: str | None,
    published_at: datetime | None = None,
) -> PublishResult:
    """Publish ``daily`` and commit it with a new manifest; ``patch`` only if it changed.

    ``published_patch_key`` is the ``content_sha256`` of the patch file that is live (the pipeline
    keeps it in its state file). When it equals ``patch.content_sha256`` and the live manifest
    still names a patch asset, that entry is carried over and the patch is not uploaded again;
    in every other case (nothing published, no patch in the release, other content) it is uploaded.
    """
    if daily.compressed_bytes >= BUDGET_BYTES:
        raise PublishRefused(
            f"{daily.name} is {daily.compressed_bytes} bytes, over the {BUDGET_BYTES} byte budget; "
            "the previous snapshot stays"
        )
    if patch.compressed_bytes >= PATCH_LIMIT_BYTES:
        raise PublishRefused(
            f"{patch.name} is {patch.compressed_bytes} bytes, over the {PATCH_LIMIT_BYTES} byte "
            "limit; the previous snapshot stays"
        )

    release = api.get_or_create_release()
    old_manifest, old_raw, old_manifest_id = _previous_manifest(api, release)
    assets = {a["name"]: a for a in release.get("assets", [])}
    old_patch = next(
        (f for f in (old_manifest or {}).get("files", []) if f.get("kind") == "patch"), None
    )
    carried = (
        old_patch is not None
        and old_patch["name"] in assets
        and published_patch_key is not None
        and published_patch_key == patch.content_sha256
    )
    patch_entry = old_patch if carried else file_entry("patch", patch)
    assert patch_entry is not None
    if patch_entry["bytes"] + daily.compressed_bytes >= TOTAL_LIMIT_BYTES:
        raise PublishRefused(
            f"patch ({patch_entry['bytes']} bytes) and daily file ({daily.compressed_bytes} bytes) "
            f"together are over {TOTAL_LIMIT_BYTES} bytes; the previous snapshot stays"
        )
    manifest = build_manifest(
        league, file_entry("daily", daily), patch_entry, min_app_version, published_at
    )

    result = PublishResult(manifest, carried_patch=carried)

    # 2. the data files first. Names carry the content hash (P3-21), so an asset with the same
    # name already holds the same bytes, and nothing the live manifest names is replaced or deleted.
    for built in ([] if carried else [patch]) + [daily]:
        existing = assets.get(built.name)
        if existing is not None:
            complete = existing.get("state", "uploaded") == "uploaded" and existing.get(
                "size"
            ) == len(built.data)
            if complete:
                continue
            # A half-finished upload of an earlier run: no manifest can name it, so replace it.
            api.delete(existing["id"])
        api.upload(release, built.name, built.data, "application/gzip")
        result.uploaded.append(built.name)

    # 3. the manifest: the commit point
    new_raw = json.dumps(manifest, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    stale_tmp = assets.get(TEMP_MANIFEST_NAME)
    if stale_tmp is not None:  # left over from an interrupted run
        api.delete(stale_tmp["id"])
    tmp_id = api.upload(release, TEMP_MANIFEST_NAME, new_raw, "application/json")
    if old_manifest_id is not None:
        api.delete(old_manifest_id)
    try:
        api.rename(tmp_id, MANIFEST_NAME)
    except PublishError as exc:
        if old_raw is not None:  # put the old manifest back so the apps are never without one
            try:
                api.upload(release, MANIFEST_NAME, old_raw, "application/json")
            except PublishError as restore_exc:
                raise PublishError(
                    f"MANIFEST MISSING: {exc}; restoring the old one failed too: {restore_exc}"
                ) from exc
        raise PublishError(
            f"could not switch to the new manifest (old one restored): {exc}"
        ) from exc
    result.uploaded.append(MANIFEST_NAME)

    # 4. superseded assets (P3-20): keep the live generation and the one before it, so an app
    # that read the previous manifest can still download its files; older generations go.
    keep = {MANIFEST_NAME, daily.name, patch_entry["name"]}
    keep |= {f["name"] for f in (old_manifest or {}).get("files", [])}
    for asset in api.refresh(release["id"]).get("assets", []):
        if asset["name"] not in keep:
            try:
                api.delete(asset["id"])
                result.deleted.append(asset["name"])
            except PublishError:
                logger.warning("could not delete the superseded asset %s", asset["name"])
    return result
