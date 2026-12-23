# Releasing ELO

ELO is released as a Windows installer (NSIS, per-user, no admin rights) on GitHub Releases. The app checks
`https://github.com/YoussefZinelabidine/Exile-Loot-Observer/releases/latest/download/latest.json` 30 seconds after
start and every 6 hours, and offers "Update available — vX (Install and restart)". Nothing is installed without a click.

## One-time setup

1. The updater key pair (minisign) exists outside the repo. The **public** key is in
   `app/src-tauri/tauri.conf.json` (`plugins.updater.pubkey`). Never replace it casually: installed apps only accept
   updates signed by the matching private key.
2. In the GitHub repo, Settings, Secrets and variables, Actions, add:
   - `TAURI_SIGNING_PRIVATE_KEY`: the private key file's content.
   - `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`: empty (the key has no password).

## Each release

1. Pick the version `X.Y.Z`. Set **the same version** in `app/package.json`, `app/src-tauri/Cargo.toml` and
   `app/src-tauri/tauri.conf.json`. (`pnpm test` has a check that they match; the release workflow checks them against
   the tag.)
2. Run the six checks in `app/` and `app/src-tauri` (see CLAUDE.md), then commit ("Release vX.Y.Z").
3. Tag and push: `git tag vX.Y.Z` and `git push origin vX.Y.Z`. The `release` workflow builds on a Windows runner.
4. Open the **draft** release it creates and check:
   - assets: `ELO_X.Y.Z_x64-setup.exe`, its `.sig`, and `latest.json` (the `version` in it is `X.Y.Z`);
   - the installer is under 30 MB (the workflow fails otherwise);
   - write short release notes (what changed, known problems).
5. Publish the release. The updater reads `releases/latest/download/latest.json`, so only a **published, non-draft,
   non-prerelease** release reaches players.
6. Install the previous version, wait or press "Check for updates" in Data and settings, and confirm it updates.

## Notes for testers (SmartScreen)

There is no paid code-signing certificate, so Windows SmartScreen shows "Windows protected your PC" on first run of
the installer. Click "More info", then "Run anyway". The installer is per-user (no admin prompt). The updater's own
signature check (minisign) protects the update path; it is separate from Windows code signing.

## Local build check

```
cd app
pnpm tauri build --config "{\"bundle\":{\"createUpdaterArtifacts\":false}}"
```

(The override is only needed without the private key: with `createUpdaterArtifacts` on, the build wants
`TAURI_SIGNING_PRIVATE_KEY`.) The installer is in `app/src-tauri/target/release/bundle/nsis/`.
