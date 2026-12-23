// Test doubles for the overlay: a manual clock and a fake NativeBridge. Used by the tests only.
import type { Clock, CopyResult, HotkeyEvent, HotkeyKind, NativeBridge, Point, Rect } from "./bridge";
import { looksLikeItemText } from "./item-text";

interface Timer {
  id: number;
  at: number;
  fn: () => void;
  every?: number;
}

/** Real macrotask flush so promise chains started by a timer can finish. */
const flush = () => new Promise<void>((r) => setImmediate(r));

export class FakeClock implements Clock {
  t = 0;
  private timers: Timer[] = [];
  private nextId = 1;

  now() {
    return this.t;
  }
  setTimeout(fn: () => void, ms: number) {
    const id = this.nextId++;
    this.timers.push({ id, at: this.t + ms, fn });
    return id;
  }
  clearTimeout(h: unknown) {
    this.timers = this.timers.filter((x) => x.id !== h);
  }
  setInterval(fn: () => void, ms: number) {
    const id = this.nextId++;
    this.timers.push({ id, at: this.t + ms, fn, every: ms });
    return id;
  }
  clearInterval(h: unknown) {
    this.clearTimeout(h);
  }
  sleep(ms: number) {
    return new Promise<void>((r) => this.setTimeout(r, ms));
  }
  /** Moves time forward, firing every due timer in order and letting async work settle after each. */
  async advance(ms: number) {
    const target = this.t + ms;
    await flush();
    for (;;) {
      const due = this.timers.filter((x) => x.at <= target).sort((a, b) => a.at - b.at || a.id - b.id)[0];
      if (!due) break;
      this.t = due.at;
      if (due.every) due.at += due.every;
      else this.timers = this.timers.filter((x) => x.id !== due.id);
      due.fn();
      await flush();
    }
    this.t = target;
    await flush();
  }
}

/**
 * A fake of the native side that follows the contract in src-tauri/OVERLAY.md: one `copyItem` call with its own
 * 500 ms throttle, a strict foreground check (the overlay does not count), a copy only after an unused hotkey press
 * within the last second, clear-if-item, one Ctrl+C, a wait of up to 500 ms, and a clipboard restore.
 */
export class FakeBridge implements NativeBridge {
  foreground = true;
  clipboard = "";
  cursor: Point = { x: 500, y: 400 };
  bounds: Rect = { x: 0, y: 0, width: 1920, height: 1080 };
  /** What the game puts on the clipboard after a Ctrl+C (null = the game never answers). */
  gameItemText: string | null = null;
  /** How long after Ctrl+C the text appears. */
  copyDelayMs = 60;
  shown = false;
  escapeActive = false;
  copies = 0;
  copyCalls = 0;
  /** Every panel rectangle the view reported, in order (null = panel hidden), and the latest one. */
  panelRects: (Rect | null)[] = [];
  panelRect: Rect | null = null;
  /** The sequence numbers of those calls, in the order they were made. */
  panelSeqs: number[] = [];
  /** Make a native call fail, to test error handling. */
  fail = { copy: false, cursor: false, foreground: false, show: false, hide: false, escape: false };
  /** Ordered record of calls that change something, for order assertions. */
  log: string[] = [];
  private running = false;
  private lastCopyAt: number | null = null;
  private pressAt: number | null = null;
  private pressUsed = true;
  private hotkeyCbs = new Set<(e: HotkeyEvent) => void>();
  private fgCbs = new Set<(g: boolean) => void>();
  private escCbs = new Set<() => void>();

  constructor(private clock: FakeClock) {}

  async copyItem({ restore }: { restore: boolean }): Promise<CopyResult> {
    this.copyCalls++;
    if (this.fail.copy) throw new Error("native side missing");
    // 1. a copy (including its late-restore watch) is already running
    if (this.running) return { status: "throttled", detail: "a copy is running" };
    // 2. throttle: 500 ms since the last Ctrl+C was sent
    if (this.lastCopyAt !== null && this.clock.now() - this.lastCopyAt < 500) return { status: "throttled" };
    // 3. an unused hotkey press within the last second
    if (this.pressAt === null || this.pressUsed || this.clock.now() - this.pressAt > 1000) {
      return { status: "error", detail: "not allowed: no recent hotkey press" };
    }
    this.pressUsed = true;
    this.running = true;
    try {
      // 4. save the clipboard; clear it only if it holds item text
      const previous = this.clipboard;
      const cleared = looksLikeItemText(previous);
      if (cleared) this.write("");
      // 5. strict foreground check right before the keystroke; refused: undo the clear
      if (!this.foreground) {
        if (cleared) this.write(previous);
        return { status: "not_foreground" };
      }
      // 6. stamp the throttle time, 7. one Ctrl+C
      this.lastCopyAt = this.clock.now();
      this.copies++;
      this.log.push("sendCopy");
      const text = this.gameItemText;
      if (text !== null) this.clock.setTimeout(() => (this.clipboard = text), this.copyDelayMs);
      // 8. poll up to 500 ms for item text
      const sentAt = this.clock.now();
      let found: string | null = null;
      for (;;) {
        if (looksLikeItemText(this.clipboard)) {
          found = this.clipboard;
          break;
        }
        if (this.clock.now() - sentAt >= 500) break;
        await this.clock.sleep(20);
      }
      // 9. restore
      if (restore) this.write(previous);
      if (found !== null) return { status: "ok", text: found };
      // 10. late watch: ~300 ms more; a late item text is replaced by the player's clipboard again
      while (this.clock.now() - sentAt < 800) {
        await this.clock.sleep(20);
        if (looksLikeItemText(this.clipboard)) {
          if (restore) this.write(previous);
          break;
        }
      }
      return { status: "no_text" };
    } finally {
      this.running = false;
    }
  }
  private write(text: string) {
    this.log.push(`write:${text === "" ? "<empty>" : text.slice(0, 12)}`);
    this.clipboard = text;
  }
  async isGameForeground() {
    if (this.fail.foreground) throw new Error("native side missing");
    return this.foreground;
  }
  onForeground(cb: (g: boolean) => void) {
    this.fgCbs.add(cb);
    return () => this.fgCbs.delete(cb);
  }
  async cursorPosition() {
    if (this.fail.cursor) throw new Error("native side missing");
    return { ...this.cursor };
  }
  async gameMonitorBounds() {
    return { ...this.bounds };
  }
  onHotkey(cb: (e: HotkeyEvent) => void) {
    this.hotkeyCbs.add(cb);
    return () => this.hotkeyCbs.delete(cb);
  }
  async setEscapeActive(active: boolean) {
    if (this.fail.escape) throw new Error("native side missing");
    this.escapeActive = active;
    this.log.push(`escape:${active}`);
  }
  onEscape(cb: () => void) {
    this.escCbs.add(cb);
    return () => this.escCbs.delete(cb);
  }
  async showOverlay() {
    if (this.fail.show) throw new Error("native side missing");
    this.shown = true;
    this.log.push("show");
  }
  async hideOverlay() {
    if (this.fail.hide) throw new Error("native side missing");
    this.shown = false;
    this.log.push("hide");
  }
  async setPanelRect(rect: Rect | null, seq: number) {
    this.panelRect = rect ? { ...rect } : null;
    this.panelRects.push(this.panelRect);
    this.panelSeqs.push(seq);
  }

  /** The key goes down (Rust sends one `pressed`, never auto-repeat). */
  press(kind: HotkeyKind) {
    this.pressAt = this.clock.now();
    this.pressUsed = false;
    for (const cb of this.hotkeyCbs) cb({ kind, phase: "pressed" });
  }
  release(kind: HotkeyKind) {
    for (const cb of this.hotkeyCbs) cb({ kind, phase: "released" });
  }
  /** Press and release. */
  tap(kind: HotkeyKind) {
    this.press(kind);
    this.release(kind);
  }
  /** Rust pushes a foreground change. */
  setForeground(isGame: boolean) {
    this.foreground = isGame;
    for (const cb of this.fgCbs) cb(isGame);
  }
  emitEscape() {
    for (const cb of this.escCbs) cb();
  }
  get hotkeyListeners() {
    return this.hotkeyCbs.size;
  }
}
