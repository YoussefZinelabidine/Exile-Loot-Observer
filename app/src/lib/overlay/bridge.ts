// The overlay's only contact with the operating system. Everything the overlay controller needs from
// Windows goes through this interface, so the state machine can be tested with a fake.
// The real implementation (tauri-bridge.ts) calls Rust commands and listens to Rust events that are specified
// in src-tauri/OVERLAY.md and implemented in src-tauri/src/overlay/.

export interface Point {
  x: number;
  y: number;
}

export interface Rect {
  x: number;
  y: number;
  width: number;
  height: number;
}

/** "quick" = Ctrl+D (verdict bubble), "panel" = Ctrl+Shift+D (full panel). Fixed this phase (P3-11). */
export type HotkeyKind = "quick" | "panel";

/**
 * Rust registers the hotkeys without auto-repeat (MOD_NOREPEAT) and reports both edges, so holding a key is one
 * press. The controller also ignores a second `pressed` of a key until its `released` arrives.
 */
export interface HotkeyEvent {
  kind: HotkeyKind;
  phase: "pressed" | "released";
}

export type CopyResult =
  | { status: "ok"; text: string }
  /** Ctrl+C was sent but no item text showed up within the wait. */
  | { status: "no_text"; detail?: string }
  /** The game is not the foreground window (strict check, right before the keystroke). Nothing was sent. */
  | { status: "not_foreground"; detail?: string }
  /** Less than 500 ms since the last copy. Nothing was sent. */
  | { status: "throttled"; detail?: string }
  | { status: "error"; detail?: string };

export interface NativeBridge {
  /**
   * The whole time-critical copy flow in ONE native call (P3-15): own 500 ms throttle, strict foreground check,
   * clear an old item from the clipboard, one Ctrl+C, wait up to 500 ms for item text, restore the player's
   * clipboard when `restore` is true. Details in src-tauri/OVERLAY.md.
   * With `restore: false` an item text that was cleared from the clipboard stays lost.
   */
  copyItem(opts: { restore: boolean }): Promise<CopyResult>;
  /**
   * True while Path of Exile is the foreground window (the overlay window itself does NOT count here).
   * Polled as a fallback to the `onForeground` events.
   */
  isGameForeground(): Promise<boolean>;
  /** Pushed by Rust when the foreground window changes between "game" and "something else". */
  onForeground(cb: (isGame: boolean) => void): () => void;
  /** Cursor position in the same coordinate space as `gameMonitorBounds`. */
  cursorPosition(): Promise<Point>;
  /** The monitor the game is on. The overlay window covers exactly this rectangle. */
  gameMonitorBounds(): Promise<Rect>;
  /** Registers the callback for the two hotkeys; returns the function that unregisters it. */
  onHotkey(cb: (e: HotkeyEvent) => void): () => void;
  /** Rust registers Esc globally only while the panel is open (P3-13); this is what it is told. */
  setEscapeActive(active: boolean): Promise<void>;
  onEscape(cb: () => void): () => void;
  showOverlay(): Promise<void>;
  hideOverlay(): Promise<void>;
  /**
   * The panel's rectangle in overlay-window CSS pixels (relative to the window), or null when the panel is hidden
   * (P3-34, answer 2). While a rectangle is set, Rust turns mouse input on for the window only while the cursor is
   * inside it; everywhere else the window stays click-through. The bubble never takes input.
   * `seq` increases with every call: the calls are asynchronous and can be applied out of order, so Rust ignores
   * any call whose `seq` is not newer than the last one it applied.
   */
  setPanelRect(rect: Rect | null, seq: number): Promise<void>;
}

/** Time source, injected so tests can run without waiting. */
export interface Clock {
  now(): number;
  sleep(ms: number): Promise<void>;
  setTimeout(fn: () => void, ms: number): unknown;
  clearTimeout(handle: unknown): void;
  setInterval(fn: () => void, ms: number): unknown;
  clearInterval(handle: unknown): void;
}

export const realClock: Clock = {
  now: () => Date.now(),
  sleep: (ms) => new Promise((r) => setTimeout(r, ms)),
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
  setInterval: (fn, ms) => setInterval(fn, ms),
  clearInterval: (h) => clearInterval(h as ReturnType<typeof setInterval>),
};
