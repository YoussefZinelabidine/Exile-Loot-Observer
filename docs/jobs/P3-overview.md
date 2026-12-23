# Phase 3: overview (draft for owner approval)

Design, "Order and parallel work", Phase 3: backend builds the snapshot builder and publisher; frontend builds the overlay and hotkeys; first end-to-end run from crawl to verdict.

Nothing here starts until the owner says so and the questions below are answered.

| Job | Agent | Design step | Depends on |
| --- | --- | --- | --- |
| P3-B1 Patch-file builder | Backend | Backend 10 (patch file) | P1-B2 importers, decision 35 (bench-craftable list) |
| P3-B2 Daily-file builder | Backend | Backend 10 (daily file) | P2-B4 aggregates, decisions P2-38, P2-39 |
| P3-B3 Publisher + nightly pipeline | Backend | Backend 10 (publish) | P3-B1, P3-B2, the public data repository |
| P3-F1 Overlay window and hotkeys | Frontend | Frontend 6 | P1-F1/F2, P2-F1, the Windows SDK |
| P3-E2E First end-to-end run | Orchestrator | Phase 3 goal | all of the above + owner actions below |

**Proposed run order:** P3-B1 and P3-F1 in parallel → P3-B2 → P3-B3 → P3-E2E.

## Owner actions needed (no code can do these)

1. **Windows SDK** (Visual Studio Installer → "Desktop development with C++" incl. a Windows 11 SDK). The overlay is mostly Rust (Windows API), and none of the Rust written so far has been compiled. P3-F1 can't be finished or tested without it.
2. **Dev database:** `.\.venv\Scripts\alembic.exe upgrade head`.
3. **`.env`:** `ELO_CONTACT_EMAIL` (project account email), `ELO_PROJECT_URL`, `ELO_DATA_DIR`, `ELO_ACCOUNT_HASH_SALT` (any long random string, kept secret), and later `ELO_GITHUB_TOKEN` (question 1).
4. **Public data repository** for snapshots (decision P2-20), e.g. `elo-data`, created by you.

## Open questions (each with a recommendation)

### Publishing

1. **GitHub token for publishing.** (a) A fine-grained personal access token with **Contents: read and write on the data repository only**, stored as `ELO_GITHUB_TOKEN` in `.env` on the machine that publishes *(recommended)*; (b) a classic token (broader access — not recommended).
2. **Where the pipeline runs for now.** (a) On your dev PC (Windows), started by hand or by Task Scheduler, until the Linux server exists *(recommended)*; (b) wait for the server.
3. **Schedule.** (a) Crawler runs continuously; once a day at 04:00 UTC: classify → aggregate → build files → publish *(recommended)*; (b) other time.
4. **Daily file over the 500 KB budget.** (a) Don't publish, keep the previous snapshot, alert *(recommended)*; (b) drop the smallest nodes until it fits, then publish with a warning.

### Snapshot content

5. **Scored item classes in the patch file.** (a) Every rare-able class in the design scope: rings, amulets, belts, helmets, body armours, gloves, boots, shields, quivers, all one- and two-handed weapons, jewels, abyss jewels; cluster jewels listed as not scored *(recommended)*; (b) a smaller first set (accessories + jewels) to keep the first run small.
6. **Prices before the poe.ninja importer (Phase 4).** (a) Publish empty `base_values` and `special_prices`: uniques show "No price listed" and the base-value boost never fires until Phase 4 *(recommended)*; (b) pull the poe.ninja importer into Phase 3.

### Overlay

7. **Detecting the game.** (a) Foreground window belongs to `PathOfExile.exe`, `PathOfExile_x64.exe`, `PathOfExileSteam.exe` or `PathOfExile_x64Steam.exe` (process name), checked when a hotkey is pressed and every 500 ms to show/hide the overlay *(recommended)*; (b) by window title only.
8. **Copy timing.** (a) Throttle: at most one copy every 500 ms; wait up to 500 ms for the new item text; restore your clipboard afterwards (setting, on by default) *(recommended, Awakened PoE Trade uses similar values)*; (b) other values.
9. **Bubble hiding.** (a) The Ctrl+D bubble hides when the mouse moves more than 30 px from where it appeared, or after 4 s *(recommended)*; (b) only on mouse move.
10. **Panel position.** (a) Ctrl+Shift+D panel opens next to the cursor, kept fully on the game's monitor; closes on Esc, on another hotkey press, or when the game loses focus *(recommended)*; (b) fixed corner.
11. **Hotkeys in this phase.** (a) Defaults Ctrl+D and Ctrl+Shift+D, fixed for now; rebinding comes with the Data and settings screen (Phase 4) *(recommended)*; (b) rebindable now.

### First end-to-end run

12. **Size of the first real crawl.** (a) After the smoke test passes: run the crawler for one ladder pull and a capped 200 characters, then classify, aggregate, build and publish one snapshot, and check a verdict in the app; then you decide whether to leave the crawler running *(recommended)*; (b) let it run a full day straight away.
