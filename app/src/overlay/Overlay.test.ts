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
