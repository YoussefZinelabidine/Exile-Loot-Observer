import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { LoadedSnapshot } from "../snapshot/loader";
import type { DailyFile, PatchFile } from "../snapshot/types";
import { createOverlayController, ENGLISH_ONLY_TEXT, NO_ITEM_TEXT, type OverlayState } from "./controller";
import { looksLikeItemText } from "./item-text";
import { FakeBridge, FakeClock } from "./fake";
import { clampInto, distance, PANEL_SIZE, placeNextToCursor, placePanel } from "./layout";

const fixtures = resolve(process.cwd(), "../shared/fixtures") + "/";
const read = (p: string) => readFileSync(fixtures + p, "utf8");
const patch: PatchFile = JSON.parse(read("snapshot/patch.json"));
const daily: DailyFile = JSON.parse(read("snapshot/daily.json"));
const snapshot: LoadedSnapshot = {
  patch,
  daily,
  freshness: {
    league: daily.league,
    published_at: "2026-11-23T05:10:00Z",
    game_patch: patch.game_patch,
    crawl_date: daily.crawl_date,
    age_days: 1,
    checked_at: "2026-11-24T00:00:00Z",
    source: "cache",
  },
};
const game = (dir: string) => read(`golden/${dir}/game.txt`).replace(/\r\n/g, "\n");

function setup(opts: { snapshot?: LoadedSnapshot | null; restoreClipboard?: boolean } = {}) {
  const clock = new FakeClock();
  const bridge = new FakeBridge(clock);
  const states: OverlayState[] = [];
  const controller = createOverlayController({
    bridge,
    clock,
    getSnapshot: () => (opts.snapshot === undefined ? snapshot : opts.snapshot),
    restoreClipboard: opts.restoreClipboard,
  });
  controller.subscribe((s) => states.push(s));
  controller.start();
  return { clock, bridge, controller, states };
}

/** Presses a hotkey and lets the copy flow finish (item text arrives after 60 ms, polled every 20 ms). */
async function press(t: ReturnType<typeof setup>, kind: "quick" | "panel", ms = 200) {
  t.bridge.tap(kind);
  await t.clock.advance(ms);
}

const bubble = (t: ReturnType<typeof setup>) => {
  const s = t.controller.state;
  if (s.kind !== "bubble") throw new Error("expected a bubble, got " + s.kind);
  return s;
};

afterEach(() => vi.restoreAllMocks());

describe("copy flow (P3-8)", () => {
  it("sends one Ctrl+C, reads the item and shows the verdict bubble", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.clipboard = "my own clipboard";
    await press(t, "quick");
    expect(t.bridge.copies).toBe(1);
    expect(bubble(t)).toMatchObject({ text: "KEEP", tone: "keep" });
    expect(t.bridge.shown).toBe(true);
  });

  it("clears an item text left on the clipboard before copying, and restores the player's clipboard after", async () => {
    const t = setup();
    t.bridge.gameItemText = game("004-boots-no-buyer");
    t.bridge.clipboard = game("001-ring-keep-life-attack"); // an old item
    await press(t, "quick");
    expect(t.bridge.log.slice(0, 2)).toEqual(["write:<empty>", "sendCopy"]);
    expect(bubble(t).text).toBe("NO BUYER"); // the new item, not the old one
    expect(t.bridge.clipboard).toContain("Item Class: Rings"); // restored: the old item text was the player's
  });

  it("restores a normal clipboard text (no clearing needed)", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.clipboard = "grocery list";
    await press(t, "quick");
    expect(t.bridge.log[0]).toBe("sendCopy");
    expect(t.bridge.clipboard).toBe("grocery list");
  });

  it("does not restore when the setting is off", async () => {
    const t = setup({ restoreClipboard: false });
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.clipboard = "grocery list";
    await press(t, "quick");
    expect(t.bridge.clipboard).toContain("Item Class:");
  });

  it("throttles to one copy per 500 ms", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.tap("quick");
    await t.clock.advance(100);
    t.bridge.tap("quick"); // 100 ms after the first
    await t.clock.advance(100);
    t.bridge.tap("quick"); // 200 ms
    await t.clock.advance(100);
    expect(t.bridge.copies).toBe(1);
    await t.clock.advance(400); // now > 500 ms since the first copy
    t.bridge.tap("quick");
    await t.clock.advance(200);
    expect(t.bridge.copies).toBe(2);
  });

  it("gives up after 500 ms when no item text arrives, says so, and still restores the clipboard", async () => {
    const t = setup();
    t.bridge.gameItemText = null;
    t.bridge.clipboard = "keep me";
    t.bridge.tap("quick");
    await t.clock.advance(499);
    expect(t.controller.state.kind).toBe("hidden"); // still waiting
    await t.clock.advance(250); // still inside the ~300 ms late watch after the 500 ms wait
    expect(t.controller.state.kind).toBe("hidden");
    await t.clock.advance(100);
    expect(bubble(t)).toMatchObject({ text: NO_ITEM_TEXT, tone: "message" });
    expect(t.bridge.clipboard).toBe("keep me");
  });

  it("does nothing when the game is not the foreground window", async () => {
    const t = setup();
    t.bridge.foreground = false;
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick");
    expect(t.bridge.copies).toBe(0);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.shown).toBe(false);
  });
});

describe("bubble (Ctrl+D, P3-9)", () => {
  it("shows PRICE CHECK and NO BUYER with their tones", async () => {
    const t = setup();
    t.bridge.gameItemText = game("009-amulet-low-data-cap");
    await press(t, "quick");
    expect(bubble(t)).toMatchObject({ text: "PRICE CHECK", tone: "check" });
    await t.clock.advance(5000);
    t.bridge.gameItemText = game("004-boots-no-buyer");
    await press(t, "quick");
    expect(bubble(t)).toMatchObject({ text: "NO BUYER", tone: "none" });
  });

  it("appears next to the cursor and stays on the game monitor", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.cursor = { x: 1900, y: 1070 }; // bottom right corner
    await press(t, "quick");
    const { position, bounds } = bubble(t);
    expect(position.x).toBeLessThan(1900);
    expect(position.y).toBeLessThan(1070);
    expect(position.x).toBeGreaterThanOrEqual(bounds.x);
    expect(position.y).toBeGreaterThanOrEqual(bounds.y);
  });

  it("hides after 4 s", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100);
    await t.clock.advance(3800);
    expect(t.controller.state.kind).toBe("bubble");
    await t.clock.advance(400);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.shown).toBe(false);
  });

  it("hides when the mouse moves more than 30 px, not before", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100);
    t.bridge.cursor = { x: 500 + 29, y: 400 };
    await t.clock.advance(300);
    expect(t.controller.state.kind).toBe("bubble");
    t.bridge.cursor = { x: 500 + 31, y: 400 };
    await t.clock.advance(150);
    expect(t.controller.state.kind).toBe("hidden");
  });

  it("a new press replaces the bubble and the old timers do not hide the new one", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100);
    await t.clock.advance(3000); // old bubble nearly expired
    t.bridge.gameItemText = game("004-boots-no-buyer");
    await press(t, "quick", 200);
    expect(bubble(t).text).toBe("NO BUYER");
    await t.clock.advance(1500); // 4 s after the first, 1.5 s after the second
    expect(t.controller.state.kind).toBe("bubble");
    await t.clock.advance(3000);
    expect(t.controller.state.kind).toBe("hidden");
  });
});

describe("panel (Ctrl+Shift+D, P3-10)", () => {
  it("opens the full panel next to the cursor, inside the game monitor", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.cursor = { x: 600, y: 500 };
    await press(t, "panel");
    const s = t.controller.state;
    expect(s.kind).toBe("panel");
    if (s.kind !== "panel") return;
    expect(s.check.kind).toBe("result");
    expect(s.position.x).toBeGreaterThan(600); // to the right of the cursor
    expect(s.position.y).toBeGreaterThanOrEqual(0);
    expect(s.position.y + PANEL_SIZE.height).toBeLessThanOrEqual(1080);
  });

  it("flips to the left of the cursor near the right edge and stays on a second monitor's bounds", async () => {
    const t = setup();
    t.bridge.bounds = { x: 1920, y: 0, width: 1920, height: 1080 }; // game on the right monitor
    t.bridge.cursor = { x: 3800, y: 1060 };
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    const s = t.controller.state;
    if (s.kind !== "panel") throw new Error("no panel");
    expect(s.position.x + PANEL_SIZE.width).toBeLessThanOrEqual(3840);
    expect(s.position.x).toBeGreaterThanOrEqual(1920);
    expect(s.position.y + PANEL_SIZE.height).toBeLessThanOrEqual(1080);
  });

  it("stays open (no timeout, no mouse rule)", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    t.bridge.cursor = { x: 100, y: 100 };
    await t.clock.advance(20_000);
    expect(t.controller.state.kind).toBe("panel");
  });

  it("closes on Esc", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    t.controller.escape();
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.shown).toBe(false);
  });

  it("closes on another hotkey press, without copying again", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    await t.clock.advance(1000);
    await press(t, "quick", 100);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.copies).toBe(1);
    await t.clock.advance(1000);
    await press(t, "panel"); // and a press after that copies again
    expect(t.bridge.copies).toBe(2);
    expect(t.controller.state.kind).toBe("panel");
  });

  it("closes when the game loses focus (polled every 500 ms)", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    t.bridge.foreground = false;
    await t.clock.advance(600);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.shown).toBe(false);
  });

  it("a bubble also hides when the game loses focus", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100);
    t.bridge.foreground = false;
    await t.clock.advance(600);
    expect(t.controller.state.kind).toBe("hidden");
  });

  it("focus lost while the copy is still running: nothing is shown afterwards", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.copyDelayMs = 300;
    t.bridge.tap("quick");
    await t.clock.advance(100);
    t.bridge.foreground = false;
    await t.clock.advance(1000);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.shown).toBe(false);
  });
});

describe("messages instead of a verdict", () => {
  it("non-English item: 'ELO currently supports the English client'", async () => {
    const t = setup();
    t.bridge.gameItemText = game("008-french-client-unsupported");
    await press(t, "quick");
    expect(bubble(t)).toMatchObject({ text: ENGLISH_ONLY_TEXT, tone: "message" });
  });

  it("unsupported item", async () => {
    const t = setup();
    t.bridge.gameItemText = "Item Class: Maps\nRarity: Normal\nDunes Map\n--------\nItem Level: 80";
    await press(t, "quick");
    expect(bubble(t).text).toBe("ELO can't score this kind of item yet.");
  });

  it("no data yet", async () => {
    const t = setup({ snapshot: null });
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick");
    expect(bubble(t)).toMatchObject({ text: "No data yet", tone: "message" });
  });

  it("unidentified item", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack").replace("--------\nItem Level", "--------\nUnidentified\n--------\nItem Level");
    await press(t, "quick");
    expect(bubble(t).text).toBe("Identify this item first");
  });

  it("the panel shows the same messages through the check screen's states", async () => {
    const t = setup();
    t.bridge.gameItemText = game("008-french-client-unsupported");
    await press(t, "panel");
    const s = t.controller.state;
    if (s.kind !== "panel") throw new Error("no panel");
    expect(s.check).toMatchObject({ kind: "error", code: "unsupported_language" });
  });
});

describe("lifecycle", () => {
  it("stop() unregisters the hotkeys and hides the overlay", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    expect(t.bridge.hotkeyListeners).toBe(1);
    t.controller.stop();
    expect(t.bridge.hotkeyListeners).toBe(0);
    expect(t.controller.state.kind).toBe("hidden");
    t.bridge.tap("quick");
    await t.clock.advance(1000);
    expect(t.bridge.copies).toBe(1);
  });

  it("start() twice registers the hotkeys once", () => {
    const t = setup();
    t.controller.start();
    expect(t.bridge.hotkeyListeners).toBe(1);
  });

  it("an error in the bridge hides the overlay and does not throw", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const t = setup();
    t.bridge.fail.copy = true;
    await press(t, "quick");
    expect(t.controller.state.kind).toBe("hidden");
  });
});

describe("helpers", () => {
  it("looksLikeItemText accepts English and non-English item copies, not ordinary text", () => {
    expect(looksLikeItemText(game("001-ring-keep-life-attack"))).toBe(true);
    expect(looksLikeItemText(game("008-french-client-unsupported"))).toBe(true);
    expect(looksLikeItemText("hello world")).toBe(false);
    expect(looksLikeItemText("")).toBe(false);
    expect(looksLikeItemText("Note: a\nline")).toBe(false);
  });

  it("layout: clamping, flipping and distance", () => {
    const b = { x: 0, y: 0, width: 1000, height: 800 };
    expect(clampInto({ x: 990, y: -5 }, { width: 100, height: 100 }, b)).toEqual({ x: 900, y: 0 });
    expect(placeNextToCursor({ x: 100, y: 100 }, { width: 50, height: 20 }, b)).toEqual({ x: 118, y: 122 });
    expect(placeNextToCursor({ x: 990, y: 100 }, { width: 50, height: 20 }, b).x).toBeLessThan(990);
    expect(placePanel({ x: 100, y: 400 }, { width: 400, height: 600 }, b).y).toBe(100); // centred, then clamped
    expect(distance({ x: 0, y: 0 }, { x: 3, y: 4 })).toBe(5);
  });
});

describe("review fixes", () => {
  it("a bubble timer that fires during a new copy does not swallow the new result (press at 3.95 s, 300 ms copy)", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100); // first bubble shown at about 60 ms: it expires at about 4.06 s
    await t.clock.advance(3800); // t = 3.9 s
    t.bridge.gameItemText = game("004-boots-no-buyer");
    t.bridge.copyDelayMs = 300;
    t.bridge.tap("quick"); // starts a 300 ms copy; the old bubble's 4 s timer fires inside it
    await t.clock.advance(600);
    expect(bubble(t).text).toBe("NO BUYER");
    expect(t.bridge.shown).toBe(true);
  });

  it("holding a key is one press: repeated pressed events are ignored until released", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.press("quick");
    t.bridge.press("quick"); // auto-repeat that slipped through
    t.bridge.press("quick");
    await t.clock.advance(300);
    expect(t.bridge.copyCalls).toBe(1);
    await t.clock.advance(1000);
    t.bridge.press("quick"); // still held (less than 2 s): no new copy
    await t.clock.advance(300);
    expect(t.bridge.copyCalls).toBe(1);
    t.bridge.release("quick");
    await t.clock.advance(100);
    t.bridge.tap("quick");
    await t.clock.advance(300);
    expect(t.bridge.copyCalls).toBe(2);
  });

  it("Esc: the native side is told while the panel is open, and the Esc event closes it", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    expect(t.bridge.escapeActive).toBe(true);
    t.bridge.emitEscape();
    await t.clock.advance(10);
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.escapeActive).toBe(false);
  });

  it("Esc is not active for a bubble, and stop() switches it off", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick");
    expect(t.bridge.escapeActive).toBe(false);
    await t.clock.advance(5000);
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    expect(t.bridge.escapeActive).toBe(true);
    t.controller.stop();
    await t.clock.advance(10);
    expect(t.bridge.escapeActive).toBe(false);
  });

  it("a foreground event hides the overlay at once, without waiting for the poll", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "panel");
    t.bridge.setForeground(false);
    expect(t.controller.state.kind).toBe("hidden");
  });

  it("the native copy refusing (not_foreground, throttled) leaves nothing on screen / does not change it", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    await press(t, "quick", 100);
    expect(bubble(t).text).toBe("KEEP");
    t.bridge.tap("quick"); // inside 500 ms: the native side says throttled
    await t.clock.advance(100);
    expect(bubble(t).text).toBe("KEEP"); // unchanged
    await t.clock.advance(1000);
    t.bridge.foreground = false;
    t.bridge.tap("quick");
    await t.clock.advance(100);
    expect(t.controller.state.kind).toBe("hidden");
  });

  it("native failures never reject and are logged once: a missing native side does not flood the console", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    const unhandled: unknown[] = [];
    const onUnhandled = (e: unknown) => unhandled.push(e);
    process.on("unhandledRejection", onUnhandled);
    const t = setup();
    t.bridge.fail = { copy: true, cursor: true, foreground: true, show: true, hide: true, escape: true };
    for (let i = 0; i < 5; i++) {
      t.bridge.tap("quick");
      await t.clock.advance(700); // also runs the 500 ms focus poll, which fails each time
    }
    await new Promise((r) => setImmediate(r));
    process.off("unhandledRejection", onUnhandled);
    expect(unhandled).toEqual([]);
    expect(t.controller.state.kind).toBe("hidden");
    const messages = err.mock.calls.map((c) => String(c[0]));
    expect(messages.length).toBeLessThanOrEqual(3); // one per kind of call, however often it fails
    expect(new Set(messages).size).toBe(messages.length);
  });

  it("a failing cursor or show call hides instead of leaving a broken overlay", async () => {
    vi.spyOn(console, "error").mockImplementation(() => {});
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.fail.show = true;
    await press(t, "quick");
    expect(t.controller.state.kind).toBe("hidden");
    await t.clock.advance(1000);
    t.bridge.fail.show = false;
    t.bridge.fail.cursor = true;
    await press(t, "quick");
    expect(t.controller.state.kind).toBe("hidden");
  });

  it("a hotkey never stays dead: focus loss while a key is held clears it", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.press("quick"); // the key goes down and its release is never reported (focus moved away)
    await t.clock.advance(300);
    expect(t.bridge.copies).toBe(1);
    t.bridge.setForeground(false);
    await t.clock.advance(700);
    t.bridge.setForeground(true);
    t.bridge.tap("quick");
    await t.clock.advance(300);
    expect(t.bridge.copies).toBe(2);
  });

  it("a poll that finds the game gone also clears held keys", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.press("quick");
    await t.clock.advance(300);
    t.bridge.foreground = false; // no event, only the 500 ms poll notices
    await t.clock.advance(700);
    t.bridge.foreground = true;
    t.bridge.tap("quick");
    await t.clock.advance(300);
    expect(t.bridge.copies).toBe(2);
  });

  it("a held entry without a release expires after 2 s", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.press("quick"); // never released
    await t.clock.advance(300);
    expect(t.bridge.copies).toBe(1);
    await t.clock.advance(1800); // 2.1 s after the press
    t.bridge.press("quick");
    await t.clock.advance(300);
    expect(t.bridge.copies).toBe(2);
  });

  it("Esc state is recorded only after the native call succeeded; a failure is logged once and retried later", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.fail.escape = true;
    await press(t, "panel");
    expect(t.controller.state.kind).toBe("panel");
    expect(t.bridge.escapeActive).toBe(false); // never set: the controller did not pretend
    t.controller.escape();
    await t.clock.advance(1000);
    await press(t, "panel");
    t.controller.escape();
    expect(err.mock.calls.filter((c) => String(c[0]).includes("setEscapeActive"))).toHaveLength(1);
    // native side comes back: the next panel registers Esc
    t.bridge.fail.escape = false;
    await t.clock.advance(1000);
    await press(t, "panel");
    expect(t.bridge.escapeActive).toBe(true);
    t.controller.escape();
    await t.clock.advance(10);
    expect(t.bridge.escapeActive).toBe(false);
  });

  it("fake: a not_foreground refusal undoes the clipboard clear (step 5)", async () => {
    const clock = new FakeClock(); // no controller: the bridge is driven directly
    const t = { clock, bridge: new FakeBridge(clock) };
    const item = game("001-ring-keep-life-attack");
    t.bridge.clipboard = item;
    t.bridge.foreground = false;
    t.bridge.press("quick");
    const r = await t.bridge.copyItem({ restore: false });
    expect(r.status).toBe("not_foreground");
    expect(t.bridge.clipboard).toBe(item);
    expect(t.bridge.log).toEqual(["write:<empty>", "write:Item Class: "]);
    expect(t.bridge.copies).toBe(0);
  });

  it("fake: a late item text is replaced by the player's clipboard again, and the command returns only after the late watch", async () => {
    const clock = new FakeClock(); // no controller: the bridge is driven directly
    const t = { clock, bridge: new FakeBridge(clock) };
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    t.bridge.copyDelayMs = 650; // after the 500 ms wait, inside the 300 ms late watch
    t.bridge.clipboard = "player text";
    t.bridge.press("quick");
    let done: string | null = null;
    const p = t.bridge.copyItem({ restore: true }).then((r) => (done = r.status));
    await t.clock.advance(600);
    expect(done).toBeNull(); // still watching
    // a second call during the watch is refused as throttled (a copy is running)
    expect((await t.bridge.copyItem({ restore: true })).status).toBe("throttled");
    await t.clock.advance(300);
    await p;
    expect(done).toBe("no_text");
    expect(t.bridge.clipboard).toBe("player text"); // the late copy did not stay
  });

  it("the fake follows the native contract: an error without a fresh hotkey press", async () => {
    const t = setup();
    t.bridge.gameItemText = game("001-ring-keep-life-attack");
    const r = await t.bridge.copyItem({ restore: true }); // no key press at all
    expect(r.status).toBe("error");
  });
});
