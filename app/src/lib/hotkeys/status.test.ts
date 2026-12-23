// @vitest-environment jsdom
import { cleanup, render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../../App.svelte";
import { DEFAULT_SETTINGS, settingsLoaded, settingsStore } from "../settings";
import { applyStatus, bannerText, hotkeyStatus, settingsLines, type HotkeyStatus } from "./status";

const quick = (ok: boolean): HotkeyStatus => ({ key: "quick", label: "Ctrl+D", ok });
const panel = (ok: boolean): HotkeyStatus => ({ key: "panel", label: "Ctrl+Shift+D", ok });
const esc = (ok: boolean): HotkeyStatus => ({ key: "escape", label: "Esc", ok });

afterEach(() => {
  cleanup();
  hotkeyStatus.set([]);
});

describe("hotkey status", () => {
  it("replaces the older result of the same key", () => {
    const l = applyStatus(applyStatus([], quick(false)), quick(true));
    expect(l).toEqual([quick(true)]);
  });

  it("has no banner while everything works or nothing was tried", () => {
    expect(bannerText([])).toBeNull();
    expect(bannerText([quick(true), panel(true)])).toBeNull();
  });

  it("names the key and the likely culprit", () => {
    expect(bannerText([quick(false), panel(true)])).toBe(
      "Ctrl+D is already used by another program, for example Awakened PoE Trade. Close it or change ELO's hotkey in Data and settings.",
    );
    expect(bannerText([quick(false), panel(false)])).toContain("Ctrl+D and Ctrl+Shift+D are already used");
    expect(bannerText([esc(false)])).toContain("Esc is used by another program");
  });

  it("lists the stash search hotkeys once they were tried", () => {
    const s2: HotkeyStatus = { key: "search2", label: "Ctrl+2", ok: false };
    const s1: HotkeyStatus = { key: "search1", label: "Ctrl+1", ok: true };
    const lines = settingsLines([s2, s1]);
    expect(lines.map((l) => l.label)).toEqual(["Ctrl+D", "Ctrl+Shift+D", "Ctrl+1", "Ctrl+2"]);
    expect(lines[3].ok).toBe(false);
    expect(bannerText([s2])).toContain("Ctrl+2 is already used by another program");
  });

  it("gives Data and settings one line per hotkey", () => {
    expect(settingsLines([]).map((l) => l.ok)).toEqual([null, null]);
    expect(settingsLines([], { quick: "Alt+K", panel: "Ctrl+F5" }).map((l) => l.label)).toEqual(["Alt+K", "Ctrl+F5"]);
    const lines = settingsLines([quick(false), panel(true)]);
    expect(lines[0]).toMatchObject({ label: "Ctrl+D", ok: false });
    expect(lines[1]).toMatchObject({ label: "Ctrl+Shift+D", ok: true });
    expect(settingsLines([esc(false)]).at(-1)).toMatchObject({ label: "Esc", ok: false });
  });
});

describe("main window banner", () => {
  it("appears when a hotkey cannot be registered and goes away when it can", async () => {
    settingsStore.set({ ...DEFAULT_SETTINGS, firstRunDone: true });
    settingsLoaded.set(true);
    render(App);
    expect(screen.queryByTestId("hotkey-banner")).toBeNull();
    hotkeyStatus.set([quick(false)]);
    expect((await screen.findByTestId("hotkey-banner")).textContent).toContain("Ctrl+D is already used by another program");
    hotkeyStatus.set([quick(true)]);
    await vi.waitFor(() => expect(screen.queryByTestId("hotkey-banner")).toBeNull());
    expect(screen.queryByTestId("hotkey-banner")).toBeNull();
  });
});
