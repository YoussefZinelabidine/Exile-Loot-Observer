# Overlay: the Rust specification (implemented in `src/overlay/`, job P3-F1R)

The TypeScript overlay (`src/lib/overlay/`, window entry `overlay.html` + `src/overlay/`) is finished and tested
against a fake `NativeBridge` that follows this contract. The real bridge, `src/lib/overlay/tauri-bridge.ts`, calls
the commands and listens to the events below. They are implemented in `src-tauri/src/overlay/` (one module per
concern: `copy`, `clipboard`, `keys`, `foreground`, `geometry`, `hotkeys`, `native`, `window`, `item_text`); the
Windows calls sit behind small traits and are faked in the Rust unit tests. The three questions that were open
are answered under "Decisions (P3-34)" at the end.

Division of work (decision P3-15): everything time-critical or Windows-specific is native and lives in **one
command** (`overlay_copy_item`) plus the event sources. The overlay window only renders and keeps UI state (what is
shown, where, timers for the bubble, mouse-move rule).

## The overlay window

`tauri.conf.json` declares a second window, label `overlay`, `url: "overlay.html"`: transparent, undecorated,
always on top, hidden at start, not in the taskbar, no shadow, not focused when shown, drag and drop disabled.

Rust requirements:

- `overlay_show` / `overlay_hide` show and hide it. It must be shown **without activating** (`WS_EX_NOACTIVATE`,
  `SW_SHOWNOACTIVATE`) and must **never become the foreground window**, so the game keeps keyboard focus and never
  sees a focus change. Size and move it to exactly `overlay_game_monitor_bounds` (the game's monitor).
- **Click-through** (`WS_EX_TRANSPARENT`, set with raw Win32 calls) for everything except the panel: the
  bubble never blocks the game; while the panel is shown, only the panel's rectangle takes mouse input (so it can be
  scrolled and clicked) and the rest still passes through. The web layer reports the panel rectangle with
  `overlay_set_panel_rect`; Rust watches the cursor (about every 30 ms) and toggles input (see "Decisions").
- The overlay window and the main window have separate JS contexts. The overlay never downloads data: it re-reads
  the cache folder when the main window emits `elo://snapshot-updated` (and every 30 minutes as a safety net).

## "The game"

"The game" means **only the Path of Exile process**: `PathOfExile.exe`, `PathOfExile_x64.exe`,
`PathOfExileSteam.exe`, `PathOfExile_x64Steam.exe`. There is no special case for the ELO overlay window: it is shown
with `WS_EX_NOACTIVATE` and never becomes foreground, so both the foreground watcher and `overlay_is_game_foreground`
count the PoE process and nothing else.

## Command: `overlay_copy_item(restore: bool) -> CopyResult`

```
{ status: "ok", text } | { status: "no_text" | "not_foreground" | "throttled" | "error", detail? }
```

The whole copy flow in one native call, so no web-layer latency sits between "check the game is focused", "send the
keystroke" and "read the clipboard". The web layer calls it once per fresh hotkey press. The steps, in this order:

1. **Already running.** If a copy is already running (including the late-restore watch of step 10), return
   `throttled`.
2. **Throttle check.** If less than 500 ms have passed since the last `SendInput` of a Ctrl+C, return `throttled`.
3. **Unused hotkey press.** Proceed only if an unused hotkey press event arrived within the last 1 s; mark it used.
   Otherwise return `error` (`"not allowed: no recent hotkey press"`) and send nothing.
4. **Save the clipboard.** Remember the player's clipboard text. Clear the clipboard **only if it holds item text**
   (so the new copy can be told from the old one); other text is left alone. If the clipboard is unreadable or not
   text (image, files), remember that and skip the restore in step 9.
5. **Strict foreground check**, immediately before `SendInput`: the foreground window's process is a PoE process
   (see "The game"; never the overlay). If not, undo step 4 (restore what was cleared) and return `not_foreground`
   without sending anything.
6. **Stamp the throttle time** (the moment right before the keystroke).
7. **Send exactly one Ctrl+C** with `SendInput`, looking at the physical key state with `GetAsyncKeyState`:
   - if Shift is physically down, send **Shift up first** and do **NOT** send Shift down again afterwards (decision:
     ELO never re-presses keys for the player);
   - if Ctrl is already down (it is, for both hotkeys), send only C down, C up (do not toggle Ctrl);
   - otherwise send Ctrl down, C down, C up, Ctrl up.
8. **Poll** the clipboard (about every 20 ms) for up to 500 ms for item text. Item text = a first line of the form
   `Key: value` and a `--------` separator line (this also matches non-English clients, which the web layer refuses
   with a message). Found: that is `text`.
9. **Restore** when `restore` is true: put the player's previous clipboard text back. The clipboard can be locked by
   another process, so retry a few times (for example 5 tries, 20 ms apart). Skip it for an unreadable or non-text
   previous clipboard. **Do not overwrite** if the clipboard now holds other text that the player copied meanwhile.
10. **Late watch.** If no item text appeared within the 500 ms of step 8, the result will be `no_text`, but keep
    watching about 300 ms more: if item text shows up late, restore the player's clipboard again (the game's late
    copy would otherwise leave an item on it). **The command returns only after this watch**, so step 1 covers it
    and a second copy can never start while a late restore is pending.

With `restore: false` an item text that was cleared in step 4 stays lost. The settings screen must say so next to
that setting (Phase 4).

## Other commands

| Command | Returns | Notes |
| --- | --- | --- |
| `overlay_is_game_foreground` | `bool` | The strict PoE-process check of step 5, nothing else. Fallback poll every 500 ms next to the `elo://foreground` events. |
| `overlay_cursor_position` | `{ x, y }` | Same coordinate space as the bounds. |
| `overlay_game_monitor_bounds` | `{ x, y, width, height }` | The monitor the game window is on, in **logical pixels** (see "Decisions"). |
| `overlay_set_escape_active(active: bool)` | nothing | Registers or unregisters the global **Esc** hotkey. The web layer calls it with `true` whenever the panel is shown and `false` whenever it is hidden or stopped (P3-13), and records the new state only after the call succeeded. Esc is a global shortcut **only while the panel is open**; at all other times Esc goes to the game untouched. |
| `overlay_show`, `overlay_hide` | nothing | See "The overlay window". |
| `overlay_set_panel_rect(rect, seq)` | nothing | `rect` is `{ x, y, width, height }` in overlay-window CSS pixels (relative to the window) or `null` when the panel is hidden. Sent by the overlay view after the panel renders and when it moves or resizes. `seq` grows with every call (it starts at the clock); the command is async, so calls can be applied out of order, and Rust ignores a call whose `seq` is not newer than the last one applied. |

Clipboard access is **not** done from the web layer: no clipboard plugin permission is granted to the overlay window.

## Events (Rust to the web layer)

| Event | Payload | Meaning |
| --- | --- | --- |
| `elo://hotkey` | `{ kind: "quick" \| "panel", phase: "pressed" \| "released" }` | Ctrl+D is `quick`, Ctrl+Shift+D is `panel` (fixed this phase, P3-11). Emitted to the overlay window. |
| `elo://foreground` | `bool` | The foreground window changed between "the game" and "anything else". Pushed from the foreground watcher. |
| `elo://escape` | none | The global Esc was pressed (only registered while the panel is open). |
| `elo://snapshot-updated` | none | Emitted by the **main window** after it activates a new snapshot in the cache folder. The overlay reloads the cache. |

The web layer treats a hotkey as one press from `pressed` until `released`. It also never lets a key stay dead: held
keys are forgotten whenever focus leaves the game, and a `pressed` without a `released` stops blocking after 2 s.

### Hotkeys

Registered from Rust with `RegisterHotKey` and `MOD_NOREPEAT` (chosen over the global-shortcut plugin, see
"Decisions"), so holding the key gives one `WM_HOTKEY`, not a stream. They are registered **only while the game is the
foreground window** (unregister when it is not, so Ctrl+D keeps working in other programs). Drive this from the
foreground watcher below, not from polling.

**Releases.** `WM_HOTKEY` has no key-up. Rust produces `released` by watching `GetAsyncKeyState` (a short timer,
about every 10-20 ms, started at the hotkey) until the hotkey's **main key** (D) is up, then emits
`{ kind, phase: "released" }`. When the hotkeys are unregistered (focus loss), Rust emits `released` for **every key
that is still held**, so the web layer is never left waiting.

### Foreground watcher

`SetWinEventHook(EVENT_SYSTEM_FOREGROUND, ...)` pushes `elo://foreground` events and registers or unregisters the
hotkeys (and the held-key releases above). "The game" is the PoE process only (see above): the overlay never
counts, so there is no special case for show and hide either; a minimised or closed game window means "not the
game".

## Permissions

The commands are scoped per window with app-manifest permissions (`build.rs` lists every app command with
`tauri_build::AppManifest::commands`; a command missing from that list would be callable from every window). The
`overlay` capability (`capabilities/overlay.json`) grants the eight `overlay_*` commands, plus
`core:event:allow-listen` / `allow-unlisten`, plus **read-only** access to the snapshot cache
(`allow-snapshot-cache-read`, `allow-snapshot-cache-list`) because the overlay's loader re-reads the cache folder.
The `main` capability (`capabilities/default.json`) grants the six snapshot commands (download, base URL, cache
read / write / remove / list) and no overlay command. Nothing in the web layer registers global shortcuts or touches
the clipboard, so no `global-shortcut:*` and no overlay-side `clipboard-manager:*` permission is granted.

## Decisions (P3-34, owner answers of 2026-12-02)

1. **Pixels are logical.** `overlay_game_monitor_bounds` and `overlay_cursor_position` return the physical value
   divided by the scale factor of the game's monitor (`GetDpiForMonitor`, effective dpi / 96), the same space as the
   CSS pixels the overlay lays out with. The overlay window is placed on that monitor with its exact physical
   rectangle, so one logical pixel is one CSS pixel. The cursor is converted with the game monitor's scale even if it
   is on another monitor, so `cursor - bounds.origin` is always the position inside the overlay window.
2. **The web layer reports the panel rectangle** with `overlay_set_panel_rect(rect | null)` (window CSS pixels).
   While a rectangle is set, Rust checks the cursor every 30 ms and turns cursor events on only while the cursor is
   inside the rectangle (right edge and bottom edge exclusive); at all other times, and whenever no rectangle is
   set, the window is click-through. The bubble never takes input.
3. **Esc while the panel is open is swallowed**: the global Esc hotkey is a registered hotkey, so the game does not
   see that key press. It is registered only while the panel is open (`overlay_set_escape_active(true)`) and the game
   is the foreground window.

### Hotkey mechanism: `RegisterHotKey`, not the global-shortcut plugin

The plugin (global-hotkey 0.8) can express no-repeat and does report releases, but ELO needs three things it does
not give directly: registration driven by the foreground hook on the same thread (so the keys are free in every
other program), a `released` for **every held key at the moment the hotkeys are unregistered**, and a release
defined as "the main key D is up" (not "any key of the combination"). So `src/overlay/native.rs` runs one thread
with a message loop that owns `RegisterHotKey` (with `MOD_NOREPEAT`), `SetWinEventHook(EVENT_SYSTEM_FOREGROUND)`, a
15 ms release timer (only while a hotkey is held) and the 30 ms panel timer (only while a rectangle is set). The
logic is in `hotkeys.rs` behind a `HotkeyHost` trait and is unit tested. The global-shortcut plugin stays
registered in `lib.rs` as before but is not used.

### Notes on the implementation

- The overlay window is declared with `focusable: false` (`WS_EX_NOACTIVATE`). After setup it is shown, hidden,
  placed and made click-through **only with raw Win32 calls** (`window.rs`, decision P3-35): `ShowWindow(SW_SHOWNOACTIVATE)`
  plus `SetWindowPos(HWND_TOPMOST, SWP_NOACTIVATE)`, `ShowWindow(SW_HIDE)`, `WS_EX_TRANSPARENT | WS_EX_LAYERED` toggled
  with `SetWindowLongPtrW` and a no-activate frame refresh, and `SetWindowPos(SWP_NOACTIVATE)` for position and
  size. Tao's `show`, `hide`, `set_ignore_cursor_events` and other flag setters are never used, because tao shows
  with `SW_SHOW` and re-applies its flags on every change. The code logs a warning (in `overlay_show` and on every
  foreground event) if the overlay window ever becomes the foreground window.
- The click-through state and the panel watch are changed together under one lock, so they cannot disagree. The
  panel hit test uses the overlay window's real rectangle and dpi (`GetWindowRect`, `GetDpiForWindow`), so it stays
  right if the game moves to another monitor.
- The copy flow accepts item text only when `GetClipboardSequenceNumber` differs from the number recorded after
  ELO's own last clipboard write (step 4 and every restore; the number is read inside the write, before the
  clipboard is closed), so the clipboard is opened only when something changed, and an old item that is still or again on the
  clipboard is never taken for the game's copy and never ends the late watch. A failed `SendInput` undoes step 4
  regardless of the `restore` setting.
- `overlay_set_escape_active(true)` returns an error if `RegisterHotKey(Esc)` fails while the game is foreground
  (if the game is not foreground, Esc is registered when it comes back and the call succeeds).
- A foreground event that arrives while the native thread is busy (for example inside a click-through change that
  waits for the main thread) is not dropped: the hook callback posts `WM_FOREGROUND_CHANGED` to the thread's own
  queue, and the handler reads the current foreground window. A timed-out `overlay_set_escape_active(true)` is
  undone by the native thread, so Esc is never left registered while the web layer believes it failed.
- The overlay code is Windows-only: the `windows` crate and the `overlay` module are gated with `cfg(windows)`.
- If Path of Exile runs as administrator and ELO does not, Windows drops the injected Ctrl+C (UIPI) and every copy
  ends as `no_text`. Run both at the same level.
- The clipboard is owned by the overlay window while ELO writes to it (`SetClipboardData` fails without an owner).
- An empty previous clipboard is restored as empty (so a copied item does not stay behind).
- Exclusive-fullscreen games cannot show a topmost window; use windowed fullscreen.

## Debug text on the clipboard

The overlay window may call `copy_debug_info`, which puts up to 256 KB of text on the clipboard (Rust adds the first
line, `ELO <app version>`). It is the only way the web layer writes to the clipboard, and only on a button click.

## Hotkey registration status (P4-F1, decision P4-2)

Whenever a registration attempt for a hotkey (`quick` = Ctrl+D, `panel` = Ctrl+Shift+D, `escape` = Esc) ends
differently than the last attempt for that key (the first attempt counts), Rust emits `elo://hotkey-status` to the
**main** window with `{ key, label, ok }` and keeps the newest result per key. The command `overlay_hotkey_status`
(main window only) returns that list, so a banner is not missed when the event came before the window listened.
The main window shows a banner for `ok: false` and Data and settings shows one line per hotkey.

## Stash search: "Apply in game" and Ctrl+1..5 (P4-F3)

- `stash_publish` (main window): the saved searches (name + finished string, at most 5), whether the overlay panel
  lists them, and whether Ctrl+1..5 are on. Rust keeps them; the overlay window only ever gets names and a `usable`
  flag (`overlay_stash_list`, event `elo://stash-list`), never the strings.
- `stash_apply_saved(slot)` (overlay window) and the Ctrl+N hotkeys apply the string of that slot from Rust's own list.
  Both that and the internal text apply refuse empty, control-character and over-250-character text, work only while the game is the foreground window (checked again before the paste and
  before Enter), share the item copy's 500 ms throttle and "one game action at a time", and put the player's clipboard
  back unless the player copied something else meanwhile.
- Key batches (`keys::plan_stash_keys`): `[Shift up] Ctrl+F`, wait 80 ms, `Ctrl+A Ctrl+V`, wait 80 ms, `Enter`. A Ctrl the
  player holds (the hotkeys) is never toggled.
- Ctrl+1..5 are registered only while the game is in front and only when turned on; a key another program holds is
  reported like Ctrl+D (`elo://hotkey-status`, keys `search1`..`search5`).
- `stash_copy_text` (main window) puts a finished string on the clipboard.

## Settings, re-binding and stash-apply results (P4-F4)

- `elo-settings.json` in the app data dir (written by Rust only, atomically; an old store `settings.json` is migrated once) holds the quick/panel hotkeys, `restoreClipboard`, `panelPosition`
  (`cursor`|`corner`), `closeOnMouseLeave` and `firstRunDone`. Rust loads it in `setup`; a damaged file gives defaults.
- Commands: `settings_get`, `settings_set` (validates: Ctrl or Alt needed, no Ctrl+C/V/F alone, no Alt+F4, quick != panel,
  no Ctrl+1..5 while the stash hotkeys are on), `overlay_settings` (overlay window). `settings_set` emits `elo://settings`
  to the overlay and posts `WM_REBIND` (WM_APP+5) when a hotkey changed; the native thread unregisters and re-registers
  both keys (`HotkeyMachine::rebind`). A failed registration is reported through the usual `elo://hotkey-status`.
- The copy flow releases a held Alt before sending Ctrl+C. `restoreClipboard=false` leaves the item text on the clipboard.
- Stash apply (Ctrl+1..5): waits up to 1 s for the player's Ctrl/Alt to come up, then sends its own Ctrl+F, Ctrl+A+Ctrl+V,
  Enter. A failure is emitted as `elo://stash-apply-result` `{slot, result}` to `overlay` and `main`; the overlay shows
  "Couldn't apply the search: ...". The wanted Ctrl+1..5 flag is kept in `Shared` and applied when the native thread starts.
