import { evaluateItem, UNSUPPORTED_TEXT, type CheckState } from "../check/evaluate";
import type { LoadedSnapshot } from "../snapshot/loader";
import { realClock, type Clock, type HotkeyEvent, type HotkeyKind, type NativeBridge, type Point, type Rect } from "./bridge";
import { looksLikeItemText } from "./item-text";
import { BUBBLE_SIZE, distance, PANEL_SIZE, placeCorner, placeNextToCursor, placePanel } from "./layout";

// The overlay state machine (P3-7 .. P3-15). Time and all operating-system access are injected, so it runs in
// tests with a fake bridge and a fake clock. The time-critical copy flow is ONE native call (`copyItem`);
// this module only keeps UI state.

export { looksLikeItemText };

export const ENGLISH_ONLY_TEXT = "ELO currently supports the English client";
/** A `pressed` without a `released` stops blocking new presses after this long. */
const HELD_EXPIRY_MS = 2000;

export const NO_ITEM_TEXT = "Couldn't read an item";

export type BubbleTone = "keep" | "check" | "none" | "neutral" | "message";

export type OverlayState =
  | { kind: "hidden" }
  | { kind: "bubble"; text: string; tone: BubbleTone; position: Point; bounds: Rect }
  | { kind: "panel"; check: CheckState; position: Point; bounds: Rect };

export interface OverlayOptions {
  bridge: NativeBridge;
  getSnapshot: () => LoadedSnapshot | null;
  /** Where the panel opens: next to the cursor (default) or in the top right corner of the monitor (setting). */
  getPanelPlacement?: () => "cursor" | "corner";
  clock?: Clock;
  /**
   * Put the player's own clipboard back after copying (setting, on by default). With this off, an item text that
   * was on the clipboard and got cleared for the copy stays lost: say so next to the setting.
   */
  restoreClipboard?: boolean;
  /** The bubble hides after this long (P3-9). */
  bubbleHideMs?: number;
  /** ... or when the mouse moves more than this many px from where the bubble appeared (P3-9). */
  bubbleMovePx?: number;
  bubbleMovePollMs?: number;
  /** Fallback poll of the game's focus (Rust also pushes events) while the overlay is up or working (P3-7). */
  focusPollMs?: number;
}

/** What the small pill shows for a result: the verdict word, or a short message. */
export function bubbleFor(check: CheckState): { text: string; tone: BubbleTone } {
  switch (check.kind) {
    case "result":
      return { text: check.view.word, tone: check.view.tone };
    case "no_data":
      return { text: "No data yet", tone: "message" };
    case "unsupported":
      return { text: UNSUPPORTED_TEXT, tone: "message" };
    case "error":
      if (check.code === "unsupported_language") return { text: ENGLISH_ONLY_TEXT, tone: "message" };
      if (check.code === "unidentified") return { text: "Identify this item first", tone: "message" };
      return { text: NO_ITEM_TEXT, tone: "message" };
    default:
      return { text: NO_ITEM_TEXT, tone: "message" };
  }
}

export function createOverlayController(opts: OverlayOptions) {
  const { bridge } = opts;
  const clock = opts.clock ?? realClock;
  const restore = opts.restoreClipboard ?? true;
  const bubbleHideMs = opts.bubbleHideMs ?? 4000;
  const bubbleMovePx = opts.bubbleMovePx ?? 30;
  const bubbleMovePollMs = opts.bubbleMovePollMs ?? 100;
  const focusPollMs = opts.focusPollMs ?? 500;

  let state: OverlayState = { kind: "hidden" };
  const listeners = new Set<(s: OverlayState) => void>();
  let busy = false; // a copy is in progress
  let epoch = 0; // bumped by every new copy and by every hard hide, so a late copy result is dropped
  let shownId = 0; // identifies what is on screen; a bubble's timers only ever hide their own bubble
  let hideTimer: unknown = null;
  let moveTimer: unknown = null;
  let focusTimer: unknown = null;
  let escapeActive = false;
  const unsubscribers: (() => void)[] = [];
  const held = new Map<HotkeyKind, number>(); // hotkeys whose `pressed` has no `released` yet, with the time of the press
  const logged = new Set<string>();

  /** Log a failing native call once per kind: a missing native side must not flood the console. */
  function logOnce(what: string, e: unknown) {
    if (logged.has(what)) return;
    logged.add(what);
    console.error(`overlay: ${what} failed`, e);
  }

  /** Runs a native call; a rejection (or a throw) is logged once and replaced by `fallback`. */
  async function safe<T>(what: string, call: () => Promise<T>, fallback: T): Promise<T> {
    try {
      return await call();
    } catch (e) {
      logOnce(what, e);
      return fallback;
    }
  }

  /**
   * Tells the native side whether Esc should be a global key (only while the panel is open). The new state is
   * recorded only after the call succeeded: if it fails the old state stays (and is logged once), and the next
   * show or hide tries again. One call at a time.
   */
  let escapeBusy = false;
  async function syncEscape(): Promise<void> {
    if (escapeBusy) return;
    escapeBusy = true;
    try {
      for (;;) {
        const wanted = state.kind === "panel";
        if (wanted === escapeActive) return;
        const ok = await safe("setEscapeActive", async () => (await bridge.setEscapeActive(wanted), true), false);
        if (!ok) return;
        escapeActive = wanted;
      }
    } finally {
      escapeBusy = false;
    }
  }

  function set(next: OverlayState) {
    state = next;
    void syncEscape();
    for (const l of listeners) l(state);
  }

  function clearWatchers() {
    if (hideTimer !== null) clock.clearTimeout(hideTimer);
    if (moveTimer !== null) clock.clearInterval(moveTimer);
    hideTimer = moveTimer = null;
  }

  /**
   * Hides what is shown. `hard` (the default) also drops a copy that is still running: used when the game loses
   * focus, on Esc and when stopping. A bubble that merely expires is a soft hide and does not touch a new copy.
   */
  function hide(hard = true) {
    if (hard) epoch++;
    clearWatchers();
    if (state.kind === "hidden") return;
    shownId++;
    set({ kind: "hidden" });
    void safe("hideOverlay", () => bridge.hideOverlay(), undefined);
  }

  async function display(next: Exclude<OverlayState, { kind: "hidden" }>) {
    clearWatchers(); // the previous bubble's timers die with it
    const id = ++shownId;
    set(next);
    const ok = await safe("showOverlay", async () => (await bridge.showOverlay(), true), false);
    if (id !== shownId) return;
    if (!ok) {
      hide();
      return;
    }
    if (next.kind !== "bubble") return; // the panel stays until Esc, another hotkey press, or focus loss
    hideTimer = clock.setTimeout(() => {
      if (id === shownId) hide(false);
    }, bubbleHideMs);
  }

  async function handle(kind: HotkeyKind) {
    if (busy) return;
    // Any hotkey press closes an open panel (P3-10); it does not copy again.
    if (state.kind === "panel") {
      hide();
      return;
    }
    busy = true;
    const mine = ++epoch;
    try {
      const result = await safe("copyItem", () => bridge.copyItem({ restore }), {
        status: "error" as const,
        detail: "copyItem failed",
      });
      if (mine !== epoch) return; // hidden (focus lost, Esc) while the copy was running
      if (result.status === "throttled") return; // the native side refused: nothing changes on screen
      if (result.status === "not_foreground" || result.status === "error") {
        if (result.status === "error") logOnce("copyItem", result.detail);
        hide();
        return;
      }
      const check: CheckState =
        result.status === "ok"
          ? evaluateItem(result.text, opts.getSnapshot())
          : { kind: "error", code: "not_an_item", message: NO_ITEM_TEXT };

      const [cursor, bounds] = await Promise.all([
        safe<Point | null>("cursorPosition", () => bridge.cursorPosition(), null),
        safe<Rect | null>("gameMonitorBounds", () => bridge.gameMonitorBounds(), null),
      ]);
      if (mine !== epoch) return;
      if (!cursor || !bounds) {
        hide();
        return;
      }
      if (kind === "panel") {
        await display({ kind: "panel", check, position: opts.getPanelPlacement?.() === "corner" ? placeCorner(PANEL_SIZE, bounds) : placePanel(cursor, PANEL_SIZE, bounds), bounds });
        return;
      }
      const { text, tone } = bubbleFor(check);
      await display({ kind: "bubble", text, tone, position: placeNextToCursor(cursor, BUBBLE_SIZE, bounds), bounds });
      if (state.kind !== "bubble") return;
      // Hide when the mouse moves away from where the cursor was when the bubble appeared (P3-9).
      const id = shownId;
      moveTimer = clock.setInterval(() => {
        void safe<Point | null>("cursorPosition", () => bridge.cursorPosition(), null).then((p) => {
          if (p && id === shownId && state.kind === "bubble" && distance(p, cursor) > bubbleMovePx) hide(false);
        });
      }, bubbleMovePollMs);
    } catch (e) {
      logOnce("hotkey", e);
      hide();
    } finally {
      busy = false;
    }
  }

  function onHotkey(e: HotkeyEvent) {
    if (e.phase === "released") {
      held.delete(e.kind);
      return;
    }
    // A repeat while the key is still down is ignored, but never for long: a lost `released` event must not
    // leave the hotkey dead, so an entry older than HELD_EXPIRY_MS no longer counts.
    const since = held.get(e.kind);
    if (since !== undefined && clock.now() - since < HELD_EXPIRY_MS) return;
    held.set(e.kind, clock.now());
    void handle(e.kind);
  }

  /** Focus left the game: the `released` events of keys held at that moment will never come. */
  function focusLost() {
    held.clear();
    if (state.kind !== "hidden" || busy) hide();
  }

  async function checkFocus() {
    // A failing check counts as "not the game": hide rather than keep an overlay up that cannot be verified.
    const fg = await safe("isGameForeground", () => bridge.isGameForeground(), false);
    if (!fg) focusLost();
  }

  /**
   * A short message at the cursor (a failed stash search from a hotkey). Never replaces an open panel or a copy in
   * progress; returns whether it was shown.
   */
  async function notice(text: string): Promise<boolean> {
    if (state.kind === "panel" || busy) return false;
    const mine = ++epoch;
    const [cursor, bounds] = await Promise.all([
      safe<Point | null>("cursorPosition", () => bridge.cursorPosition(), null),
      safe<Rect | null>("gameMonitorBounds", () => bridge.gameMonitorBounds(), null),
    ]);
    if (mine !== epoch || !cursor || !bounds || (state as { kind: string }).kind === "panel") return false;
    await display({ kind: "bubble", text, tone: "message", position: placeNextToCursor(cursor, BUBBLE_SIZE, bounds), bounds });
    return true;
  }

  /** Esc (global while the panel is open, or the window's own key handler). */
  function escape() {
    if (state.kind !== "hidden") hide();
  }

  return {
    get state(): OverlayState {
      return state;
    },
    subscribe(cb: (s: OverlayState) => void): () => void {
      listeners.add(cb);
      cb(state);
      return () => listeners.delete(cb);
    },
    /** Registers the hotkeys, Esc and the focus events, and starts the fallback focus poll. */
    start() {
      if (unsubscribers.length > 0) return;
      unsubscribers.push(
        bridge.onHotkey(onHotkey),
        bridge.onEscape(escape),
        bridge.onForeground((isGame) => {
          if (!isGame) focusLost();
        }),
      );
      focusTimer = clock.setInterval(() => void checkFocus(), focusPollMs);
    },
    stop() {
      for (const un of unsubscribers.splice(0)) un();
      if (focusTimer !== null) clock.clearInterval(focusTimer);
      focusTimer = null;
      held.clear();
      hide();
      void syncEscape(); // hide() above already asked for it; this covers a call that was in flight
    },
    escape,
    notice,
    /** Drives a hotkey press directly (tests, or a bridge that reports presses differently). */
    press: (kind: HotkeyKind) => onHotkey({ kind, phase: "pressed" }),
    release: (kind: HotkeyKind) => onHotkey({ kind, phase: "released" }),
  };
}

export type OverlayController = ReturnType<typeof createOverlayController>;
