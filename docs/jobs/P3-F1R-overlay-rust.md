# P3-F1R — Overlay: the Rust part

Agent: frontend and overlay (Sonnet). Review: Opus general-purpose, before hand-off.
Owner approval: 2026-12-02 ("Implement P3-F1 Rust"; spec and the three answers below approved).
Decision: P3-34.

## Goal

Implement the native side that the finished TypeScript overlay already calls, exactly as specified in
`app/src-tauri/OVERLAY.md` (the contract; read it first and follow it step by step). After this job, Ctrl+D and
Ctrl+Shift+D work in game against the cached snapshot.

## Owner answers to the three open points (P3-34)

1. **Pixels: logical.** `overlay_game_monitor_bounds` and `overlay_cursor_position` return logical pixels (physical
   divided by the scale factor of the game's monitor), the same space as the CSS pixels the overlay lays out with.
   The overlay window is sized and placed to the same monitor in the same space. No TypeScript conversion.
2. **Panel mouse input: the web layer reports the panel rectangle.** New command
   `overlay_set_panel_rect(rect: { x, y, width, height } | null)`, in overlay-window CSS pixels (relative to the
   window). The overlay view measures the panel after it renders (and on resize/scroll-size change) and sends it;
   `null` when the panel is hidden. While a rectangle is set, Rust watches the cursor (about every 30 ms) and turns
   cursor events on only while the cursor is inside it; at all other times the window is click-through. The bubble
   never takes input.
   - TypeScript changes allowed for this only: `bridge.ts` (new method), `tauri-bridge.ts`, `fake.ts` (records the
     calls), the overlay view that measures the panel, and tests for it. Everything else in the finished TS stays
     as it is.
3. **Esc while the panel is open: swallowed.** The global Esc closes the panel and does not reach the game
   (a registered hotkey already does this).

## Files

- New `app/src-tauri/src/overlay/` (one module per concern, e.g. `copy.rs`, `clipboard.rs`, `keys.rs`,
  `foreground.rs`, `hotkeys.rs`, `window.rs`, `mod.rs`).
- `app/src-tauri/src/lib.rs`: register the commands, start the foreground watcher in `setup`.
- `app/src-tauri/Cargo.toml`: the `windows` crate (MIT/Apache) with only the features needed. Use the existing
  `tauri-plugin-global-shortcut` for hotkeys only if it gives no-repeat and the required release behaviour;
  otherwise `RegisterHotKey` directly. Say which in the hand-off.
- `app/src-tauri/build.rs` + `capabilities/overlay.json` (+ `default.json` if needed): per-window command
  permissions as in OVERLAY.md "Permissions" (overlay commands only for `overlay`, snapshot commands only for `main`).
- The main window emits `elo://snapshot-updated` after it activates a new snapshot (check whether the TS already does;
  if not, add only that emit).
- The TS files listed in answer 2.
- `app/src-tauri/OVERLAY.md`: remove "interface stub, NOT implemented", record the three answers, note the hotkey
  mechanism chosen.

## Rules

- Follow OVERLAY.md's 10-step copy flow in order; no extra keys pressed for the player (P3-15a); the overlay window
  is never activated or foreground.
- "Item text" detection must agree with `app/src/lib/overlay/item-text.ts`.
- No `unsafe` outside small, commented wrappers around Win32 calls. No panics on Win32 failure: return `error` with a
  short detail.
- No network, no new plugins, no clipboard access from the web layer.
- Anything the spec does not settle: stop and report it, do not choose.
- Git is read-only. Do not run the app against the game; the owner does the in-game test.

## Tests

- Rust unit tests with the Windows calls behind a small trait and faked: item-text detection (incl. a non-English
  item), already-running and 500 ms throttle, "no recent hotkey press", clear-only-item-text, not-foreground undo,
  key sequence for Shift down / Ctrl down / neither, poll timeout to `no_text`, restore retries, no overwrite of new
  player text, late-watch restore, PoE process-name matching (all four names, case-insensitive), panel-rect hit test
  and logical/physical conversion.
- `cargo fmt --check`, `cargo clippy -- -D warnings`, `cargo test`, `cargo build`.
- App: `pnpm test`, `pnpm check`, `pnpm build` still pass (new tests for the panel-rect reporting).

## Hand-off

List of files, which hotkey mechanism, test counts, and an in-game checklist for the owner: Ctrl+D bubble on a rare
item; Ctrl+Shift+D panel, scroll and click in it, clicks outside it reach the game; Esc closes the panel and the game
menu does not open; Ctrl+D in another program is untouched; the player's clipboard text survives a copy; alt-tab
while the panel is open hides it.
