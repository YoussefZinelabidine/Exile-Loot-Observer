// @vitest-environment jsdom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { cleanup, render } from "@testing-library/svelte";
import { tick } from "svelte";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Rect } from "../lib/overlay/bridge";
import { createOverlayController } from "../lib/overlay/controller";
import { FakeBridge, FakeClock } from "../lib/overlay/fake";
import Overlay from "./Overlay.svelte";

// The view reports the panel rectangle to Rust (P3-34, answer 2): after it renders, when it moves or resizes,
// and null when no panel is shown. The bubble never reports a rectangle.

const item = readFileSync(resolve(process.cwd(), "../shared/fixtures/golden/001-ring-keep-life-attack/game.txt"), "utf8").replace(
  /\r\n/g,
  "\n",
);

let boxes: Rect;
let resizeCallbacks: (() => void)[] = [];

beforeEach(() => {
  boxes = { x: 120, y: 80, width: 480, height: 300 };
  resizeCallbacks = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(cb: () => void) {
        resizeCallbacks.push(cb);
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(
    () => ({ left: boxes.x, top: boxes.y, width: boxes.width, height: boxes.height }) as DOMRect,
  );
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function setup() {
  const clock = new FakeClock();
  const bridge = new FakeBridge(clock);
  bridge.gameItemText = item;
  const controller = createOverlayController({ bridge, clock, getSnapshot: () => null });
  controller.start();
  render(Overlay, { controller, setPanelRect: (r: Rect | null, s: number) => bridge.setPanelRect(r, s) });
  await tick();
  return { clock, bridge, controller };
}

async function hotkey(t: Awaited<ReturnType<typeof setup>>, kind: "quick" | "panel") {
  t.bridge.tap(kind);
  await t.clock.advance(200);
  await tick();
}

describe("panel rectangle reporting", () => {
  it("reports nothing at start (Rust starts with no rectangle) and never a rectangle for the bubble", async () => {
    const t = await setup();
    expect(t.bridge.panelRects).toEqual([]);
    await hotkey(t, "quick");
    expect(t.controller.state.kind).toBe("bubble");
    expect(t.bridge.panelRects.every((r) => r === null)).toBe(true);
  });

  it("reports the measured rectangle once the panel has rendered", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    expect(t.controller.state.kind).toBe("panel");
    expect(t.bridge.panelRect).toEqual({ x: 120, y: 80, width: 480, height: 300 });
  });

  it("reports a new rectangle when the panel is resized", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    boxes = { x: 120, y: 80, width: 480, height: 220 };
    for (const cb of resizeCallbacks) cb();
    await tick();
    expect(t.bridge.panelRect).toEqual({ x: 120, y: 80, width: 480, height: 220 });
  });

  it("reports a new rectangle when the window is resized", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    boxes = { x: 10, y: 20, width: 480, height: 300 };
    window.dispatchEvent(new Event("resize"));
    await tick();
    expect(t.bridge.panelRect).toEqual({ x: 10, y: 20, width: 480, height: 300 });
  });

  it("does not send the same rectangle twice", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    const count = t.bridge.panelRects.length;
    for (const cb of resizeCallbacks) cb();
    window.dispatchEvent(new Event("resize"));
    await tick();
    expect(t.bridge.panelRects).toHaveLength(count);
  });

  it("numbers every call so Rust can drop one that arrives late", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    boxes = { x: 10, y: 20, width: 480, height: 300 };
    window.dispatchEvent(new Event("resize"));
    t.controller.escape();
    await t.clock.advance(10);
    await tick();
    expect(t.bridge.panelSeqs.length).toBeGreaterThanOrEqual(3);
    for (let i = 1; i < t.bridge.panelSeqs.length; i++) {
      expect(t.bridge.panelSeqs[i]).toBeGreaterThan(t.bridge.panelSeqs[i - 1]);
    }
    expect(t.bridge.panelRects.at(-1)).toBeNull();
  });

  it("reports null when the panel is hidden", async () => {
    const t = await setup();
    await hotkey(t, "panel");
    expect(t.bridge.panelRect).not.toBeNull();
    t.controller.escape();
    await t.clock.advance(10);
    await tick();
    expect(t.controller.state.kind).toBe("hidden");
    expect(t.bridge.panelRect).toBeNull();
  });

  it("retries after a failed call when the rectangle is measured again", async () => {
    const t = await setup();
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    let fail = true;
    const original = t.bridge.setPanelRect.bind(t.bridge);
    t.bridge.setPanelRect = async (r, s) => {
      if (fail) throw new Error("native side missing");
      return original(r, s);
    };
    await hotkey(t, "panel");
    expect(err).toHaveBeenCalled();
    fail = false;
    for (const cb of resizeCallbacks) cb();
    await tick();
    expect(t.bridge.panelRect).toEqual({ x: 120, y: 80, width: 480, height: 300 });
  });
});

describe("saved stash searches in the panel", () => {
  async function withStash(list: { show: boolean; items: { slot: number; name: string; usable: boolean }[] }) {
    const clock = new FakeClock();
    const bridge = new FakeBridge(clock);
    bridge.gameItemText = item;
    const controller = createOverlayController({ bridge, clock, getSnapshot: () => null });
    controller.start();
    const applied: number[] = [];
    let push: (l: typeof list) => void = () => {};
    const stash = {
      get: async () => list,
      onChange: (cb: (l: typeof list) => void) => ((push = cb), () => {}),
      apply: async (slot: number) => (applied.push(slot), { status: "ok" as const }),
    };
    const view = render(Overlay, { controller, setPanelRect: (r: Rect | null, s: number) => bridge.setPanelRect(r, s), stash });
    await tick();
    bridge.tap("panel");
    await clock.advance(200);
    await tick();
    return { view, applied, push: (l: typeof list) => push(l) };
  }

  it("lists the searches and applies one on click", async () => {
    const t = await withStash({ show: true, items: [{ slot: 1, name: "Life ring", usable: true }, { slot: 2, name: "Too long", usable: false }] });
    const box = t.view.getByTestId("overlay-stash");
    const buttons = box.querySelectorAll("button");
    expect(buttons).toHaveLength(2);
    expect((buttons[1] as HTMLButtonElement).disabled).toBe(true);
    buttons[0].click();
    await vi.waitFor(() => expect(box.textContent).toContain("Applied."));
    expect(t.applied).toEqual([1]);
  });

  it("shows nothing while the setting is off, and follows changes pushed from Rust", async () => {
    const t = await withStash({ show: false, items: [{ slot: 1, name: "A", usable: true }] });
    expect(t.view.queryByTestId("overlay-stash")).toBeNull();
    t.push({ show: true, items: [{ slot: 1, name: "A", usable: true }] });
    await tick();
    expect(t.view.queryByTestId("overlay-stash")).not.toBeNull();
  });
});

describe("panel position and close on mouse leave (settings)", () => {
  async function open(opts: { corner?: boolean; leave?: boolean }) {
    const clock = new FakeClock();
    const bridge = new FakeBridge(clock);
    bridge.gameItemText = item;
    const controller = createOverlayController({
      bridge,
      clock,
      getSnapshot: () => null,
      getPanelPlacement: () => (opts.corner ? "corner" : "cursor"),
    });
    controller.start();
    render(Overlay, {
      controller,
      setPanelRect: (r: Rect | null, s: number) => bridge.setPanelRect(r, s),
      closeOnMouseLeave: () => !!opts.leave,
      cursorPosition: () => bridge.cursorPosition(),
      leavePollMs: 5,
    });
    await tick();
    bridge.tap("panel");
    await clock.advance(200);
    await tick();
    return { bridge, controller, clock };
  }
  const realWait = (ms: number) => new Promise((r) => setTimeout(r, ms));

  it("opens next to the cursor by default and in the top right corner when asked", async () => {
    const a = await open({});
    const s = a.controller.state;
    if (s.kind !== "panel") throw new Error("no panel");
    expect(s.position.x).toBe(500 + 24);
    cleanup();
    const b = await open({ corner: true });
    const c = b.controller.state;
    if (c.kind !== "panel") throw new Error("no panel");
    expect(c.position).toEqual({ x: 1920 - 480 - 24, y: 24 });
  });

  it("closes after the mouse was on the panel and left it, not before", async () => {
    const t = await open({ leave: true });
    expect(t.controller.state.kind).toBe("panel");
    // the cursor starts outside the panel (it opens beside it): nothing happens
    await realWait(40);
    expect(t.controller.state.kind).toBe("panel");
    // onto the panel (mocked rect 120,80 480x300), then well away from it
    t.bridge.cursor = { x: 200, y: 150 };
    await realWait(40);
    expect(t.controller.state.kind).toBe("panel");
    t.bridge.cursor = { x: 130, y: 400 }; // just below: within the 24 px margin
    await realWait(40);
    expect(t.controller.state.kind).toBe("panel");
    t.bridge.cursor = { x: 1500, y: 900 };
    await vi.waitFor(() => expect(t.controller.state.kind).toBe("hidden"));
  });

  it("never closes on its own while the setting is off", async () => {
    const t = await open({ leave: false });
    t.bridge.cursor = { x: 200, y: 150 };
    await realWait(30);
    t.bridge.cursor = { x: 1500, y: 900 };
    await realWait(60);
    expect(t.controller.state.kind).toBe("panel");
  });
});

describe("notice (a failed stash search hotkey)", () => {
  it("shows a message bubble at the cursor, but never over an open panel", async () => {
    const clock = new FakeClock();
    const bridge = new FakeBridge(clock);
    const controller = createOverlayController({ bridge, clock, getSnapshot: () => null });
    controller.start();
    render(Overlay, { controller, setPanelRect: (r: Rect | null, s: number) => bridge.setPanelRect(r, s) });
    expect(await controller.notice("Couldn't apply the search: x")).toBe(true);
    const s = controller.state;
    expect(s.kind === "bubble" && s.text).toBe("Couldn't apply the search: x");
    expect(s.kind === "bubble" && s.tone).toBe("message");
    controller.escape();
    bridge.gameItemText = item;
    bridge.tap("panel");
    await clock.advance(200);
    await tick();
    expect(controller.state.kind).toBe("panel");
    expect(await controller.notice("again")).toBe(false);
    expect(controller.state.kind).toBe("panel");
  });
});
