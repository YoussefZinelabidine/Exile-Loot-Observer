import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { CopyResult, HotkeyEvent, NativeBridge, Point, Rect } from "./bridge";

/** Subscribes to a Rust event; the returned function unsubscribes (also if it is called before `listen` resolves). */
function on<T>(event: string, cb: (payload: T) => void): () => void {
  let off: (() => void) | null = null;
  let cancelled = false;
  void listen<T>(event, (e) => cb(e.payload))
    .then((un) => (cancelled ? un() : (off = un)))
    .catch(() => {
      // not running inside the Tauri app: there are simply no events
    });
  return () => {
    cancelled = true;
    off?.();
  };
}

/**
 * The real NativeBridge: the commands and events specified in src-tauri/OVERLAY.md and implemented in
 * src-tauri/src/overlay/. Outside the Tauri app the calls reject (the controller logs that once) and no events arrive.
 * The clipboard is handled inside `overlay_copy_item`; the web layer never touches it.
 */
export function createTauriBridge(): NativeBridge {
  return {
    copyItem: ({ restore }) => invoke<CopyResult>("overlay_copy_item", { restore }),
    isGameForeground: () => invoke<boolean>("overlay_is_game_foreground"),
    onForeground: (cb) => on<boolean>("elo://foreground", cb),
    cursorPosition: () => invoke<Point>("overlay_cursor_position"),
    gameMonitorBounds: () => invoke<Rect>("overlay_game_monitor_bounds"),
    onHotkey: (cb) => on<HotkeyEvent>("elo://hotkey", cb),
    setEscapeActive: (active) => invoke<void>("overlay_set_escape_active", { active }),
    onEscape: (cb) => on<null>("elo://escape", () => cb()),
    showOverlay: () => invoke<void>("overlay_show"),
    hideOverlay: () => invoke<void>("overlay_hide"),
    setPanelRect: (rect, seq) => invoke<void>("overlay_set_panel_rect", { rect, seq }),
  };
}
