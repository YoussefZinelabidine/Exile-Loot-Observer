# P2-F1 · Snapshot loader

- **Agent:** frontend agent (Sonnet) · **Status:** questions answered 2026-11-24 (all recommendations accepted, see P2-overview); waiting for "implement" go-ahead
- **Design sections:** App data and size; Implementation → Frontend 2

## Goal

Fully automatic: on start-up and every few hours,
- fetch `manifest.json` and download only the files whose SHA-256 changed;
- verify SHA-256 and schema version, gunzip;
- keep only the latest patch and daily file in the app data folder;
- fall back to the cached copy when offline;
- expose data freshness.

Readers ignore unknown fields (schema README). A daily file is used only with the patch file it names (`patch_ref`).

## Split

- TypeScript (`app/src/lib/snapshot/`): all logic behind an injected `fetchBytes(url)` and a storage interface, fully tested with Vitest (fixtures from `shared/fixtures/snapshot`).
- Rust (`app/src-tauri/`): one command that downloads bytes from the configured host only (question 22). Needs the Windows SDK to compile.

## Acceptance tests

Manifest unchanged → no download; one file changed → only that file downloaded; bad checksum → keep the old copy; unknown schema version → keep the old copy and show "update the app"; offline → cached copy; patch/daily mismatch → keep the old pair.
