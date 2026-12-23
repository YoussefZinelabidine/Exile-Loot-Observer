// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { get } from "svelte/store";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import App from "../App.svelte";
import { hotkeyStatus } from "../lib/hotkeys/status";
import { DEFAULT_SETTINGS, settingsLoaded, settingsStore, type Settings } from "../lib/settings";
import type { LoadedSnapshot } from "../lib/snapshot/loader";
import { setSnapshot, snapshotStatus } from "../lib/snapshot/source";
import type { DailyFile, PatchFile } from "../lib/snapshot/types";
import { MemoryPrefs } from "../lib/stash-search/saved";
import { createStashService } from "../lib/stash-search/service";
import { snapshotSource } from "../lib/snapshot/source";
import DataSettings from "./DataSettings.svelte";

const invoked: { cmd: string; args: unknown }[] = [];
let rejectSet: string | null = null;
vi.mock("@tauri-apps/api/core", () => ({
  invoke: async (cmd: string, args: { settings?: Settings }) => {
    invoked.push({ cmd, args });
    if (cmd === "settings_set") {
      if (rejectSet) throw rejectSet;
      return args.settings;
    }
    if (cmd === "settings_get") return { ...DEFAULT_SETTINGS };
    return undefined;
  },
}));
vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn(async () => {}) }));

const dir = resolve(process.cwd(), "../shared/fixtures/snapshot") + "/";
const patch: PatchFile = JSON.parse(readFileSync(dir + "patch.json", "utf8"));
const daily: DailyFile = JSON.parse(readFileSync(dir + "daily.json", "utf8"));
const snapshot = (validated: boolean): LoadedSnapshot => ({
  patch,
  daily: { ...daily, validated },
  freshness: { league: daily.league, published_at: "x", game_patch: patch.game_patch, crawl_date: daily.crawl_date, age_days: 1, checked_at: "x", source: "network" },
});

let publishes: unknown[][];
async function service() {
  publishes = [];
  const s = createStashService({
    storage: new MemoryPrefs(),
    actions: { publish: async (...a) => void publishes.push(a) },
    snapshot: snapshotSource,
  });
  await s.start();
  return s;
}

beforeEach(() => {
  invoked.length = 0;
  rejectSet = null;
  settingsStore.set(structuredClone(DEFAULT_SETTINGS));
  settingsLoaded.set(true);
  hotkeyStatus.set([]);
});
afterEach(() => {
  cleanup();
  setSnapshot(null);
});

const saved = () => invoked.filter((i) => i.cmd === "settings_set").map((i) => (i.args as { settings: Settings }).settings);

describe("Data and settings screen", () => {
  it("shows the data numbers and the verdict status; unvalidated data says KEEP is never shown", async () => {
    setSnapshot(snapshot(false));
    render(DataSettings, { service: await service() });
    const rows = screen.getByTestId("data-rows").textContent!;
    for (const part of ["League", "Accounts", "Characters", "Game patch"]) expect(rows).toContain(part);
    expect(screen.getByTestId("verdict-status").textContent).toBe("Verdicts not validated yet. KEEP is never shown until validation.");
    cleanup();
    setSnapshot(snapshot(true));
    render(DataSettings, { service: await service() });
    expect(screen.getByTestId("verdict-status").dataset.validated).toBe("true");
  });

  it("without data it says so; check now is there and shows the last check", async () => {
    snapshotStatus.set({ status: "offline", message: "Offline: using the saved copy.", checkedAt: new Date().toISOString() });
    render(DataSettings, { service: await service() });
    expect(screen.getByTestId("data-freshness").textContent).toContain("No data yet");
    expect(screen.getByTestId("data-status").textContent).toContain("Offline");
    expect(screen.getByTestId("data-status").textContent).toContain("Checked just now");
    expect(screen.getByTestId("check-now")).toBeTruthy();
  });

  it("shows the notices with the exact disclaimer and the credits", async () => {
    render(DataSettings, { service: await service() });
    expect(screen.getByTestId("disclaimer").textContent).toBe("This product isn't affiliated with or endorsed by Grinding Gear Games in any way.");
    const text = document.body.textContent!;
    expect(text).toContain("windowed fullscreen");
    expect(text).toContain("English game client only");
    expect(screen.getByRole("button", { name: "poe.re" })).toBeTruthy();
    expect(screen.getByRole("button", { name: "poe.ninja" })).toBeTruthy();
    expect(text).toContain("Prices from");
  });

  it("changes a hotkey with the key-capture field and saves it through Rust", async () => {
    render(DataSettings, { service: await service() });
    const field = screen.getByTestId("capture-Quick check");
    expect(field.textContent).toContain("Ctrl+D");
    await fireEvent.click(field);
    expect(field.textContent).toContain("Press the new keys");
    await fireEvent.keyDown(field, { code: "ControlLeft", ctrlKey: true });
    expect(field.textContent).toContain("Press the new keys"); // modifier only: still waiting
    await fireEvent.keyDown(field, { code: "KeyK", ctrlKey: true, altKey: true });
    await waitFor(() => expect(saved()).toHaveLength(1));
    expect(saved()[0].quick).toEqual({ ctrl: true, alt: true, shift: false, key: "K" });
    await waitFor(() => expect(field.textContent).toContain("Ctrl+Alt+K"));
  });

  it("refuses a bare key, Esc cancels, a duplicate is refused with a reason", async () => {
    render(DataSettings, { service: await service() });
    const field = screen.getByTestId("capture-Quick check");
    await fireEvent.click(field);
    await fireEvent.keyDown(field, { code: "KeyK" });
    expect(screen.getByRole("alert").textContent).toMatch(/Ctrl or Alt/);
    await fireEvent.keyDown(field, { code: "Escape" });
    expect(field.textContent).toContain("Ctrl+D");
    expect(saved()).toHaveLength(0);
    await fireEvent.click(field);
    await fireEvent.keyDown(field, { code: "KeyD", ctrlKey: true, shiftKey: true }); // the panel's key
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/can't both be Ctrl\+Shift\+D/));
    expect(saved()).toHaveLength(0);
  });

  it("Rust's refusal is shown and the old key stays", async () => {
    rejectSet = "Quick check: nope";
    render(DataSettings, { service: await service() });
    const field = screen.getByTestId("capture-Quick check");
    await fireEvent.click(field);
    await fireEvent.keyDown(field, { code: "KeyK", ctrlKey: true });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toBe("Quick check: nope"));
    expect(get(settingsStore).quick.key).toBe("D");
  });

  it("a changed hotkey clears its old conflict message", async () => {
    hotkeyStatus.set([{ key: "quick", label: "Ctrl+D", ok: false }]);
    render(DataSettings, { service: await service() });
    expect(screen.getByTestId("hotkey-lines").textContent).toContain("Used by another program");
    const field = screen.getByTestId("capture-Quick check");
    await fireEvent.click(field);
    await fireEvent.keyDown(field, { code: "KeyK", ctrlKey: true });
    await waitFor(() => expect(screen.getByTestId("hotkey-lines").textContent).not.toContain("Used by another program"));
  });

  it("Ctrl+1..5 toggle blocks a hotkey on Ctrl+digit and is shared with the Stash screen's service", async () => {
    const s = await service();
    render(DataSettings, { service: s });
    await fireEvent.click(screen.getByTestId("search-hotkeys"));
    await waitFor(() => expect(get(s.prefs).hotkeys).toBe(true));
    const field = screen.getByTestId("capture-Quick check");
    await fireEvent.click(field);
    await fireEvent.keyDown(field, { code: "Digit2", ctrlKey: true });
    await waitFor(() => expect(screen.getByRole("alert").textContent).toMatch(/Ctrl\+1 to Ctrl\+5/));
    expect(saved()).toHaveLength(0);
    await waitFor(() => expect(publishes.at(-1)?.[2]).toBe(true));
  });

  it("panel position, close on leave and the clipboard toggle are saved; the clipboard note appears when off", async () => {
    render(DataSettings, { service: await service() });
    expect(screen.queryByTestId("restore-off-note")).toBeNull();
    expect((screen.getByTestId("restore-clipboard") as HTMLInputElement).checked).toBe(true);
    await fireEvent.click(screen.getByTestId("restore-clipboard"));
    await waitFor(() => expect(saved().at(-1)!.restoreClipboard).toBe(false));
    expect(await screen.findByTestId("restore-off-note")).toBeTruthy();
    await fireEvent.change(screen.getByTestId("panel-position"), { target: { value: "corner" } });
    await waitFor(() => expect(saved().at(-1)!.panelPosition).toBe("corner"));
    await fireEvent.click(screen.getByTestId("close-on-leave"));
    await waitFor(() => expect(saved().at(-1)!.closeOnMouseLeave).toBe(true));
  });

  it("the overlay list toggle uses the same store as the Stash search screen", async () => {
    const s = await service();
    render(DataSettings, { service: s });
    await fireEvent.click(screen.getByTestId("overlay-list"));
    await waitFor(() => expect(get(s.prefs).overlayList).toBe(true));
    await waitFor(() => expect(publishes.at(-1)?.[1]).toBe(true));
  });

  it("reset puts both hotkeys back", async () => {
    settingsStore.update((x) => ({ ...x, quick: { ctrl: false, alt: true, shift: false, key: "K" } }));
    render(DataSettings, { service: await service() });
    await fireEvent.click(screen.getByTestId("reset-hotkeys"));
    await waitFor(() => expect(saved().at(-1)!.quick).toEqual(DEFAULT_SETTINGS.quick));
  });
});

describe("first run", () => {
  it("shows once the settings were read and the flag is not set, then not again", async () => {
    settingsStore.set({ ...structuredClone(DEFAULT_SETTINGS), firstRunDone: false });
    settingsLoaded.set(true);
    render(App);
    const screenEl = screen.getByTestId("first-run");
    for (const part of ["Ctrl+D", "Ctrl+Shift+D", "windowed fullscreen", "English", "Awakened PoE Trade"]) {
      expect(screenEl.textContent).toContain(part);
    }
    expect(screen.getByTestId("first-run-disclaimer").textContent).toBe(
      "This product isn't affiliated with or endorsed by Grinding Gear Games in any way.",
    );
    await fireEvent.click(screen.getByTestId("get-started"));
    await waitFor(() => expect(screen.queryByTestId("first-run")).toBeNull());
    expect(saved().at(-1)!.firstRunDone).toBe(true);
    expect(screen.getByRole("navigation", { name: "Main menu" })).toBeTruthy();
  });

  it("is not shown while the settings are still loading, or when it was done before", async () => {
    settingsLoaded.set(false);
    render(App);
    expect(screen.queryByTestId("first-run")).toBeNull();
    cleanup();
    settingsLoaded.set(true);
    settingsStore.set({ ...structuredClone(DEFAULT_SETTINGS), firstRunDone: true });
    render(App);
    expect(screen.queryByTestId("first-run")).toBeNull();
  });

  it("shows the player's own hotkeys", async () => {
    settingsStore.set({ ...structuredClone(DEFAULT_SETTINGS), quick: { ctrl: false, alt: true, shift: false, key: "K" } });
    settingsLoaded.set(true);
    render(App);
    expect(screen.getByTestId("first-run").textContent).toContain("Alt+K");
  });
});
