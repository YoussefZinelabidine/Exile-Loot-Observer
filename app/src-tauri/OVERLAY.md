# Overlay: the Rust specification (interface stub, NOT implemented)

The TypeScript overlay (`src/lib/overlay/`, window entry `overlay.html` + `src/overlay/`) is finished and tested
against a fake `NativeBridge` that follows this contract. The real bridge, `src/lib/overlay/tauri-bridge.ts`, calls
the commands and listens to the events below. None of them exist yet: they need the Windows SDK to be written and
tested. Until then the overlay window stays hidden and nothing happens when a hotkey is pressed; the web layer logs
each failing call once.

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
- **Click-through** (`WS_EX_TRANSPARENT` / `set_ignore_cursor_events(true)`) for everything except the panel: the
  bubble never blocks the game; while the panel is shown, only the panel's rectangle takes mouse input (so it can be
  scrolled and clicked) and the rest still passes through. The webview can report the panel rectangle, or Rust can
  toggle hit-testing by cursor position.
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
| `overlay_game_monitor_bounds` | `{ x, y, width, height }` | The monitor the game window is on. Decide and document physical vs logical pixels (DPI scaling); the overlay window and both commands must agree. |
| `overlay_set_escape_active(active: bool)` | nothing | Registers or unregisters the global **Esc** hotkey. The web layer calls it with `true` whenever the panel is shown and `false` whenever it is hidden or stopped (P3-13), and records the new state only after the call succeeded. Esc is a global shortcut **only while the panel is open**; at all other times Esc goes to the game untouched. |
| `overlay_show`, `overlay_hide` | nothing | See "The overlay window". |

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

Registered from Rust with `RegisterHotKey` and `MOD_NOREPEAT` (or the global-shortcut plugin if it can express
no-repeat), so holding the key gives one `WM_HOTKEY`, not a stream. They are registered **only while the game is the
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

Scope the commands per window with app-manifest permissions (`tauri_build::Attributes::app_manifest` with the
commands listed), so only the `overlay` window can call the overlay commands and only the `main` window can call
the snapshot commands. The `overlay` capability (`capabilities/overlay.json`) currently grants only
`core:event:allow-listen` and `core:event:allow-unlisten`; add the overlay command permissions there when they
exist. Nothing in the web layer registers global shortcuts, so no `global-shortcut:*` permission is granted.

## Still open

1. Physical vs logical pixels on high-DPI monitors.
2. How the panel's click-capturing rectangle is reported to Rust (webview message, or Rust hit-tests).
3. Whether the global Esc should be swallowed or passed on to the game while the panel is open (swallowing is the
   obvious choice).
