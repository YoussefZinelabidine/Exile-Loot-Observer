# Phase 4 + Phase 5 status (2026-12-23)

Since 2026-12-23 the owner lets the orchestrator choose and commit on its own (decision P4-0). Agents list their
own choices in their hand-off (P4-1). Every job below passed a fresh Opus review and is committed on `develop`.

| Job | Agent | Commit |
| --- | --- | --- |
| P3-F1R Overlay Rust part | Frontend | ceb104c |
| P4-C1 Adaptive sampling, update monitor, league changeover, nightly backup | Crawler | 8e9184f |
| P4-A1 GitHub Actions (tests, release, daily upstream check) | Frontend + orchestrator | e4567a7 |
| P4-B1 poe.ninja economy importer; base / unique / cluster prices in the daily file | Backend | 2803f1e |
| P4-B2 Patch file: poe.re stash fragments + trade ids | Backend | 733cd61 (built with the Phase 3 patch builder) |
| P5-C1 Validation trade listings collector | Crawler | a35be47 |
| P5-B1 Validation evaluation + overnight ops (migrations 0006, 0007) | Backend + crawler | 38f351f |
| P4-F1 Why panel, trade search, hotkey conflict banner | Frontend | cbbe5ad |
| P4-F2 What to farm | Frontend | cbbe5ad |
| P4-F3 Stash search builder (saved searches, apply in game, Ctrl+1–5) | Frontend | cbbe5ad |
| P4-F4 Data and settings, first run, configurable hotkeys | Frontend | cbbe5ad |
| P4-F5 Packaging + auto-updater | Frontend | 3507c91 |
| P4-B3 Not-scored / not-a-mod lines counted apart | Backend | 69c5bb0 |
| P4-B4 Mod recognition coverage (unrecognised explicit lines 34 % → 17 % on a real sample) | Backend | see git log |

Decisions: `docs/decisions.md` P4-0 … P4-8, P5-1, P5-2. Validation method: `docs/validation.md`. Releases:
`docs/release.md`.

## Live state on 2026-12-23

- Database: 15,026 characters from 14,673 accounts (Covens). Migrations at 0007.
- Static data: RePoE and poe.re 3.30.0.9.2 activated (were 3.30.0.4.3); skill tree 550fb34ae7fc.
- Natural roll rates for 3.30.0.9.2 simulated (run 2, 52 min). Pipeline (22:23): published
  `daily-2026-12-23-af1daea3.json.gz` with `patch-3.30.0.9.2-b5b88eb7.json.gz`. Mod lines: 427,280 checked, 162,528 not
  scored (cluster jewels), 2,274 not a mod, 28,778 unrecognised (was 77,037 on the older data and code). Backup written.
  The nightly now simulates rates itself when a newly activated patch has none (task limit 4 h).
- Task Scheduler: "ELO nightly" (05:00) and "ELO validate" (01:10, smoke-sized) registered and enabled. "ELO crawler"
  registered but **disabled** at the owner's request: enable and start it again with
  `Enable-ScheduledTask -TaskName "ELO crawler"; Start-ScheduledTask -TaskName "ELO crawler"`.
- Validation: no listings yet. Needs the crawler-independent "ELO validate" task to run at full caps for at least 3
  nights (see `docs/validation.md`).

## Owner steps still open

1. **First release:** add the key file `%USERPROFILE%\.elo-keys\elo-updater.key` (its contents) as the GitHub Actions
   secret `TAURI_SIGNING_PRIVATE_KEY` and an empty `TAURI_SIGNING_PRIVATE_KEY_PASSWORD`, push `develop` to `main`, tag
   `v0.1.0`, review the draft release, publish (`docs/release.md`). Back up the key file somewhere safe: losing it
   means installed apps can never update.
2. **In-game checks:** stash search apply (Ctrl+A, Ctrl+V), Ctrl+1–5, hotkey rebinding, panel position, update card
   (after a second release).
3. **Validation caps:** after the first night's log confirms the trade policies, clear `ELO_VALIDATE_LIMITS` in
   `ops/windows/validate.cmd`.
4. **Keep scheduled workflows alive** (HANDOFF 9.4 item 4): only matters if the code repository is public. GitHub
   then disables the daily upstream check after 60 days without a commit; re-enable it on the Actions tab, or keep
   committing.
