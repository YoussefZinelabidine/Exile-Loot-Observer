"""Publisher tests: a fake GitHub releases API, no network."""

import hashlib
import json
import logging
import re
from dataclasses import replace
from datetime import UTC, date, datetime

import httpx
import pytest

from backend.common.config import Settings
from backend.common.snapshot_models import Daily, Patch
from backend.snapshot.daily import build_daily_document
from backend.snapshot.files import BuiltFile, build_file
from backend.snapshot.publish import (
    MANIFEST_NAME,
    TEMP_MANIFEST_NAME,
    GitHubReleases,
    PublishError,
    PublishRefused,
    make_client,
    publish,
)
from backend.tests.fake_github import REPO, FakeGitHub
from backend.tests.schema_check import assert_valid
from backend.tests.test_snapshot_daily import run_data
from backend.tests.test_snapshot_patch import document as patch_document

NOW = datetime(2026, 11, 29, 5, 0, tzinfo=UTC)
TOKEN = "ghp_SECRET_TOKEN_VALUE"


def daily_file(day: int = 29) -> BuiltFile:
    doc = build_daily_document(run_data(run_date=date(2026, 11, day)), "3.30.0.4.3", NOW)
    return build_file(f"daily-2026-11-{day:02d}", doc, Daily, "daily file")


def patch_file(poere: str = "3.30.0.4.3", version: str = "3.30.0.4.3") -> BuiltFile:
    """A patch file; another ``poere`` version changes its content but not its game patch."""
    doc = patch_document(repoe_version=version, poere_patch=poere)
    return build_file(f"patch-{version}", doc, Patch, "patch file")


def releases(fake: FakeGitHub, attempts: int = 3) -> GitHubReleases:
    return GitHubReleases(fake.client(), REPO, attempts=attempts, sleep=lambda s: None)


def run_publish(fake, daily, patch, key="auto", **kw):
    """``key='auto'``: the patch is live already (key = its own content hash)."""
    if key == "auto":
        key = patch.content_sha256
    return publish(
        releases(fake), league="Covens", daily=daily, patch=patch, published_patch_key=key,
        min_app_version="0.0.1", published_at=NOW, **kw,
    )  # fmt: skip


def manifest_of(fake: FakeGitHub) -> dict:
    return json.loads(fake.by_name(MANIFEST_NAME))


def assert_live_manifest_is_intact(fake: FakeGitHub) -> None:
    """Every file the live manifest names exists and has exactly the listed bytes."""
    for entry in manifest_of(fake)["files"]:
        data = fake.by_name(entry["name"])
        assert hashlib.sha256(data).hexdigest() == entry["sha256"], entry["name"]
        assert len(data) == entry["bytes"]


# ---------------------------------------------------------------- content-named assets


def test_data_assets_are_named_by_their_content():
    patch, daily = patch_file(), daily_file()
    assert patch.name == f"patch-3.30.0.4.3-{patch.sha256[:8]}.json.gz"
    assert daily.name == f"daily-2026-11-29-{daily.sha256[:8]}.json.gz"
    assert re.fullmatch(r"daily-2026-11-29-[0-9a-f]{8}\.json\.gz", daily.name)
    assert daily_file().name == daily.name  # same content, same name
    assert patch_file(poere="3.30.0.9.9").name != patch.name  # other content, other name


def test_same_patch_content_has_the_same_hash_whatever_the_build_time():
    one = patch_file()
    doc = {**one.document, "built_at": "2030-01-01T00:00:00Z"}
    later = build_file("patch-3.30.0.4.3", doc, Patch, "patch file")
    assert later.content_sha256 == one.content_sha256 and later.sha256 != one.sha256


# ---------------------------------------------------------------- the happy paths


def test_first_publish_creates_the_release_and_commits_the_manifest_last():
    fake = FakeGitHub()
    patch, daily = patch_file(), daily_file()
    result = run_publish(fake, daily, patch, key=None)
    assert fake.names() == sorted([MANIFEST_NAME, patch.name, daily.name])
    manifest = manifest_of(fake)
    assert_valid(manifest, "manifest")  # the JSON Schema itself
    assert manifest["league"] == "Covens" and manifest["min_app_version"] == "0.0.1"
    assert manifest["published_at"] == "2026-11-29T05:00:00Z"
    by_kind = {f["kind"]: f for f in manifest["files"]}
    assert by_kind["patch"] == {
        "kind": "patch", "name": patch.name, "schema_version": 1, "sha256": patch.sha256,
        "bytes": patch.compressed_bytes, "uncompressed_bytes": patch.uncompressed_bytes,
        "game_patch": "3.30.0.4.3",
    }  # fmt: skip
    assert by_kind["daily"]["crawl_date"] == "2026-11-29" and by_kind["daily"]["name"] == daily.name
    assert fake.by_name(daily.name) == daily.data  # the real bytes were uploaded
    assert_live_manifest_is_intact(fake)
    uploads = [k for m, k in fake.log if m == "POST" and k.startswith("upload ")]
    assert uploads[-1] == f"upload {TEMP_MANIFEST_NAME}"  # the manifest is the last upload
    assert uploads[:2] == [f"upload {patch.name}", f"upload {daily.name}"]
    assert result.uploaded == [patch.name, daily.name, MANIFEST_NAME] and not result.carried_patch


def test_an_unchanged_patch_is_carried_and_the_previous_generation_is_kept():  # P3-20
    fake = FakeGitHub()
    patch = patch_file()
    first, second, third = daily_file(28), daily_file(29), daily_file(30)
    run_publish(fake, first, patch, key=None)
    result = run_publish(fake, second, patch)  # the patch content is unchanged
    assert result.carried_patch and result.uploaded == [second.name, MANIFEST_NAME]
    assert result.deleted == []  # the live generation and the one before it stay
    assert fake.names() == sorted([MANIFEST_NAME, patch.name, first.name, second.name])
    assert_live_manifest_is_intact(fake)
    again = run_publish(fake, third, patch)
    assert again.deleted == [first.name]  # the generation before the previous one goes
    assert fake.names() == sorted([MANIFEST_NAME, patch.name, second.name, third.name])
    assert_valid(manifest_of(fake), "manifest")


def test_changed_patch_content_is_uploaded_and_the_old_one_stays_one_generation():
    fake = FakeGitHub()
    old, new = patch_file(), patch_file(poere="3.30.0.9.9")  # same game patch, new poe.re data
    run_publish(fake, daily_file(28), old, key=None)
    result = run_publish(fake, daily_file(29), new, key=old.content_sha256)
    assert not result.carried_patch and new.name in result.uploaded
    assert {old.name, new.name} <= set(fake.names())  # the live manifest's old patch is still there
    run_publish(fake, daily_file(30), new, key=new.content_sha256)
    assert old.name not in fake.names()
    assert_live_manifest_is_intact(fake)


def test_the_patch_is_uploaded_when_the_release_has_none_even_if_the_key_matches():
    fake = FakeGitHub()
    patch = patch_file()
    run_publish(fake, daily_file(28), patch, key=None)
    asset_id = next(i for i, a in fake.assets.items() if a["name"] == patch.name)
    del fake.assets[asset_id]  # the release lost its patch
    result = run_publish(fake, daily_file(29), patch)  # the state says it is live
    assert not result.carried_patch and patch.name in result.uploaded
    assert_live_manifest_is_intact(fake)


@pytest.mark.parametrize("damage", ["short", "open"])
def test_a_half_finished_upload_with_the_target_name_is_replaced(damage):
    fake = FakeGitHub(release_exists=True)
    patch, daily = patch_file(), daily_file()
    half = daily.data[:10] if damage == "short" else daily.data
    fake.put(daily.name, half, state="uploaded" if damage == "short" else "open")
    result = run_publish(fake, daily, patch, key=None)
    assert daily.name in result.uploaded and fake.by_name(daily.name) == daily.data
    assert sum(1 for n in fake.names() if n == daily.name) == 1
    assert_live_manifest_is_intact(fake)
    # a complete asset with the same name is left alone
    again = run_publish(fake, daily, patch)
    assert daily.name not in again.uploaded


def test_republishing_identical_files_uploads_only_the_manifest():
    fake = FakeGitHub()
    patch, daily = patch_file(), daily_file()
    run_publish(fake, daily, patch, key=None)
    again = run_publish(fake, daily, patch)
    assert again.uploaded == [MANIFEST_NAME] and again.deleted == []


def test_a_stale_temporary_manifest_from_an_interrupted_run_is_cleaned_up():
    fake = FakeGitHub(release_exists=True)
    fake.put(TEMP_MANIFEST_NAME, b"{}")
    run_publish(fake, daily_file(), patch_file(), key=None)
    assert TEMP_MANIFEST_NAME not in fake.names() and MANIFEST_NAME in fake.names()


# ---------------------------------------------------------------- failures keep the manifest valid


def seeded() -> tuple[FakeGitHub, bytes, list[str]]:
    fake = FakeGitHub()
    run_publish(fake, daily_file(28), patch_file(), key=None)
    return fake, fake.by_name(MANIFEST_NAME), fake.names()


def server_error(match: str):
    return lambda method, key: httpx.Response(500) if match in f"{method} {key}" else None


def test_a_failed_patch_upload_leaves_the_live_manifest_and_its_files_intact():
    # the reviewer's probe: a poe.re-only update whose patch upload fails
    fake, old_manifest, old_names = seeded()
    new_patch = patch_file(poere="3.30.0.9.9")
    fake.inject = server_error(f"upload {new_patch.name}")
    with pytest.raises(PublishError, match="gave up after 3 attempts"):
        run_publish(fake, daily_file(29), new_patch, key=patch_file().content_sha256)
    assert fake.by_name(MANIFEST_NAME) == old_manifest and fake.names() == old_names
    assert_live_manifest_is_intact(fake)  # the manifest still names existing, matching assets


def test_a_failed_daily_upload_leaves_the_old_snapshot_untouched():
    fake, old_manifest, old_names = seeded()
    next_daily = daily_file(29)
    fake.inject = server_error(f"upload {next_daily.name}")
    with pytest.raises(PublishError, match="gave up after 3 attempts"):
        run_publish(fake, next_daily, patch_file())
    assert fake.by_name(MANIFEST_NAME) == old_manifest and fake.names() == old_names
    assert_live_manifest_is_intact(fake)


def test_a_failed_manifest_upload_keeps_the_old_manifest_in_place():
    fake, old_manifest, _ = seeded()
    fake.inject = server_error(f"upload {TEMP_MANIFEST_NAME}")
    with pytest.raises(PublishError):
        run_publish(fake, daily_file(29), patch_file())
    assert fake.by_name(MANIFEST_NAME) == old_manifest
    assert_live_manifest_is_intact(fake)


def test_a_failed_switch_restores_the_old_manifest():
    fake, old_manifest, _ = seeded()
    fake.inject = server_error("PATCH")
    with pytest.raises(PublishError, match="old one restored"):
        run_publish(fake, daily_file(29), patch_file())
    assert fake.by_name(MANIFEST_NAME) == old_manifest  # the apps always have a manifest
    assert_live_manifest_is_intact(fake)


def test_a_failed_switch_and_failed_restore_is_reported_loudly():
    fake, _, _ = seeded()

    def inject(method, key):
        if method == "PATCH":
            return httpx.Response(500)
        if key == f"upload {MANIFEST_NAME}":  # the restore
            return httpx.Response(500)
        return None

    fake.inject = inject
    with pytest.raises(PublishError, match="MANIFEST MISSING"):
        run_publish(fake, daily_file(29), patch_file())


def test_failing_to_delete_superseded_assets_does_not_fail_the_publish():
    fake = FakeGitHub()
    patch = patch_file()
    first = daily_file(28)
    run_publish(fake, first, patch, key=None)
    run_publish(fake, daily_file(29), patch)
    victim = next(i for i, a in fake.assets.items() if a["name"] == first.name)
    original = fake.handle

    def flaky(request):
        if request.method == "DELETE" and request.url.path.endswith(f"/{victim}"):
            return httpx.Response(500)
        return original(request)

    api = GitHubReleases(httpx.Client(transport=httpx.MockTransport(flaky)), REPO, attempts=2,
                         sleep=lambda s: None)  # fmt: skip
    result = publish(
        api, league="Covens", daily=daily_file(30), patch=patch,
        published_patch_key=patch.content_sha256, min_app_version=None, published_at=NOW,
    )  # fmt: skip
    assert result.deleted == [] and daily_file(30).name in fake.names()
    assert "min_app_version" not in manifest_of(fake)
    assert_live_manifest_is_intact(fake)


# ---------------------------------------------------------------- budgets, retries, secrets


def test_over_budget_files_are_refused_before_any_request():
    fake = FakeGitHub()
    big = replace(daily_file(), compressed_bytes=600_000)
    with pytest.raises(PublishRefused, match="over the 500000 byte budget"):
        run_publish(fake, big, patch_file(), key=None)
    huge_patch = replace(patch_file(), compressed_bytes=10_500_000)
    with pytest.raises(PublishRefused, match="byte limit"):
        run_publish(fake, daily_file(), huge_patch, key=None)
    assert fake.log == []  # nothing was sent, the previous snapshot stays


def test_patch_and_daily_together_must_stay_under_10_mb():
    fake = FakeGitHub()
    heavy_patch = replace(patch_file(), compressed_bytes=9_900_000)
    with pytest.raises(PublishRefused, match="together are over"):
        run_publish(fake, replace(daily_file(), compressed_bytes=200_000), heavy_patch, key=None)
    assert fake.assets == {}  # refused before anything was uploaded


def test_transient_errors_are_retried_and_client_errors_are_not():
    fake = FakeGitHub()
    calls = {"n": 0}
    original = fake.handle

    def flaky(request):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("boom")
        if calls["n"] == 2:
            return httpx.Response(503)
        return original(request)

    api = GitHubReleases(
        httpx.Client(transport=httpx.MockTransport(flaky)), REPO, sleep=lambda s: None
    )
    assert (
        api.get_or_create_release()["id"] == 7 and calls["n"] >= 4
    )  # 2 failures, then 404 + create
    forbidden = GitHubReleases(
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403))), REPO,
        sleep=lambda s: None,
    )  # fmt: skip
    with pytest.raises(PublishError, match="HTTP 403"):
        forbidden.get_or_create_release()


def test_backoff_waits_between_attempts():
    waits: list[float] = []
    api = GitHubReleases(
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(502))), REPO,
        attempts=3, sleep=waits.append,
    )  # fmt: skip
    with pytest.raises(PublishError):
        api.get_or_create_release()
    assert waits == [2.0, 4.0]


def test_retry_after_is_honoured_on_429_but_capped():
    waits: list[float] = []
    answers = iter([
        httpx.Response(429, headers={"Retry-After": "7"}),
        httpx.Response(429, headers={"Retry-After": "99999"}),
        httpx.Response(200, json={"id": 7, "assets": []}),
    ])  # fmt: skip
    api = GitHubReleases(
        httpx.Client(transport=httpx.MockTransport(lambda r: next(answers))), REPO,
        attempts=3, sleep=waits.append,
    )  # fmt: skip
    assert api.get_or_create_release()["id"] == 7
    assert waits == [7.0, 120.0]  # the server's wait, never more than two minutes


def settings(**over) -> Settings:
    base = {
        "_env_file": None, "db_host": "h", "db_name": "n", "db_user": "u", "db_pass": "p",
        "data_repo": REPO, "github_token": TOKEN, "project_url": "https://example.invalid/elo",
        "contact_email": "ops@example.invalid",
    }  # fmt: skip
    base.update(over)
    return Settings(**base)


def test_the_client_sends_the_token_and_the_user_agent_and_never_logs_the_token(caplog):
    fake = FakeGitHub()
    client, repo = make_client(settings(), transport=httpx.MockTransport(fake.handle))
    api = GitHubReleases(client, repo, sleep=lambda s: None)
    with caplog.at_level(logging.DEBUG):
        publish(api, league="Covens", daily=daily_file(), patch=patch_file(),
                published_patch_key=None, min_app_version=None)  # fmt: skip
    seen = fake.headers_seen[0]
    assert seen["authorization"] == f"Bearer {TOKEN}"
    assert (
        seen["user-agent"].startswith("ELO/")
        and "https://example.invalid/elo" in seen["user-agent"]
    )
    assert TOKEN not in caplog.text
    failing = GitHubReleases(
        httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)),
                     headers={"Authorization": f"Bearer {TOKEN}"}),
        REPO, sleep=lambda s: None,
    )  # fmt: skip
    with pytest.raises(PublishError) as info:
        failing.get_or_create_release()
    assert TOKEN not in str(info.value)


def test_make_client_needs_the_repository_and_the_token():
    for bad in ({"data_repo": None}, {"data_repo": "no-slash"}, {"github_token": None}):
        with pytest.raises(PublishError, match="ELO_DATA_REPO"):
            make_client(settings(**bad))
