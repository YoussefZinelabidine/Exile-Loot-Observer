import { get } from "svelte/store";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { checkedLine, dataRows, verdictStatus } from "./data-status";
import {
  bindingLabel,
  captureKey,
  DEFAULT_SETTINGS,
  loadSettings,
  settingsLoaded,
  settingsStore,
  updateSettings,
  validateBinding,
  validateHotkeys,
  withDefaults,
  type Binding,
  type Settings,
  type SettingsBackend,
} from "./index";
import { stashFailureText } from "../overlay/stash-result";

const b = (key: string, o: Partial<Binding> = {}): Binding => ({ ctrl: true, alt: false, shift: false, key, ...o });
const press = (code: string, o: Partial<{ ctrlKey: boolean; altKey: boolean; shiftKey: boolean; metaKey: boolean }> = {}) =>
  captureKey({ code, ctrlKey: false, altKey: false, shiftKey: false, ...o });

describe("hotkey rules", () => {
  it("labels", () => {
    expect(bindingLabel(DEFAULT_SETTINGS.quick)).toBe("Ctrl+D");
    expect(bindingLabel(DEFAULT_SETTINGS.panel)).toBe("Ctrl+Shift+D");
    expect(bindingLabel(b("K", { ctrl: false, alt: true, shift: true }))).toBe("Alt+Shift+K");
  });

  it("needs Ctrl or Alt", () => {
    expect(validateBinding(b("K", { ctrl: false }))).toMatch(/Ctrl or Alt/);
    expect(validateBinding(b("K", { ctrl: false, shift: true }))).toMatch(/Ctrl or Alt/);
    expect(validateBinding(b("K"))).toBeNull();
    expect(validateBinding(b("K", { ctrl: false, alt: true }))).toBeNull();
  });

  it("main key: letters, digits, F1..F12 only", () => {
    for (const ok of ["B", "Z", "0", "9", "F1", "F12"]) expect(validateBinding(b(ok))).toBeNull();
    for (const bad of ["", "F0", "F13", "Esc", "Escape", "d", "Tab", "DD"]) expect(validateBinding(b(bad)), bad).not.toBeNull();
  });

  it("refuses the keys ELO sends itself", () => {
    for (const k of ["A", "C", "V", "F"]) expect(validateBinding(b(k))).toMatch(/Ctrl\+C, Ctrl\+A, Ctrl\+V and Ctrl\+F itself/);
    expect(validateBinding(b("C", { shift: true }))).toBeNull();
    expect(validateBinding(b("F4", { ctrl: false, alt: true }))).toMatch(/Alt\+F4/);
  });

  it("the two hotkeys must differ", () => {
    expect(validateHotkeys(b("D"), b("D"), false)).toMatch(/can't both be Ctrl\+D/);
    expect(validateHotkeys(b("D"), b("D", { shift: true }), false)).toBeNull();
  });

  it("Ctrl+1..5 are taken only while the stash search hotkeys are on", () => {
    expect(validateHotkeys(b("3"), b("D", { shift: true }), false)).toBeNull();
    expect(validateHotkeys(b("3"), b("D", { shift: true }), true)).toMatch(/Ctrl\+1 to Ctrl\+5/);
    expect(validateHotkeys(b("D"), b("5"), true)).toMatch(/^Panel can't be Ctrl\+5/);
    expect(validateHotkeys(b("6"), b("D", { shift: true }), true)).toBeNull();
    expect(validateHotkeys(b("3", { shift: true }), b("D", { shift: true }), true)).toBeNull();
  });
});

describe("key capture", () => {
  it("waits while only modifiers are down, cancels on Esc", () => {
    expect(press("ControlLeft", { ctrlKey: true }).kind).toBe("waiting");
    expect(press("ShiftRight", { shiftKey: true }).kind).toBe("waiting");
    expect(press("AltLeft", { altKey: true }).kind).toBe("waiting");
    expect(press("Escape").kind).toBe("cancel");
    expect(press("Escape", { ctrlKey: true }).kind).toBe("cancel");
  });

  it("takes the key by its code, whatever the layout or Shift", () => {
    expect(press("KeyK", { ctrlKey: true })).toEqual({ kind: "binding", binding: b("K") });
    expect(press("KeyK", { ctrlKey: true, shiftKey: true, altKey: true })).toEqual({
      kind: "binding",
      binding: { ctrl: true, alt: true, shift: true, key: "K" },
    });
    expect(press("Digit4", { altKey: true })).toEqual({ kind: "binding", binding: b("4", { ctrl: false, alt: true }) });
    expect(press("F9", { ctrlKey: true })).toEqual({ kind: "binding", binding: b("F9") });
  });

  it("refuses bare keys, odd keys, the Windows key and ELO's own keys", () => {
    expect(press("KeyK")).toMatchObject({ kind: "refused" });
    expect(press("KeyK", { shiftKey: true })).toMatchObject({ kind: "refused" });
    expect(press("Space", { ctrlKey: true })).toMatchObject({ kind: "refused" });
    expect(press("Numpad1", { ctrlKey: true })).toMatchObject({ kind: "refused" });
    expect(press("KeyK", { ctrlKey: true, metaKey: true })).toMatchObject({ kind: "refused" });
    expect(press("KeyC", { ctrlKey: true })).toMatchObject({ kind: "refused" });
  });
});

describe("settings store", () => {
  let saved: Settings[];
  let backend: SettingsBackend;
  beforeEach(() => {
    saved = [];
    settingsStore.set(structuredClone(DEFAULT_SETTINGS));
    settingsLoaded.set(false);
    backend = {
      get: async () => DEFAULT_SETTINGS,
      set: async (s) => (saved.push(s), s),
    };
  });

  it("starts with the defaults: Ctrl+D, Ctrl+Shift+D, clipboard restored, first run not done", () => {
    const s = get(settingsStore);
    expect(s.restoreClipboard).toBe(true);
    expect(s.panelPosition).toBe("cursor");
    expect(s.closeOnMouseLeave).toBe(false);
    expect(s.firstRunDone).toBe(false);
  });

  it("fills in what an older or partial settings object lacks", () => {
    const s = withDefaults({ restoreClipboard: false, quick: { key: "K", alt: true } as Binding });
    expect(s.restoreClipboard).toBe(false);
    expect(s.quick).toEqual({ ctrl: true, alt: true, shift: false, key: "K" });
    expect(s.panel).toEqual(DEFAULT_SETTINGS.panel);
    expect(withDefaults(null)).toEqual(DEFAULT_SETTINGS);
  });

  it("loads from Rust and marks itself loaded; a failing backend leaves the defaults and no first-run screen", async () => {
    await loadSettings({ get: async () => ({ ...DEFAULT_SETTINGS, firstRunDone: true, restoreClipboard: false }), set: backend.set });
    expect(get(settingsLoaded)).toBe(true);
    expect(get(settingsStore).restoreClipboard).toBe(false);
    expect(get(settingsStore).firstRunDone).toBe(true);

    settingsStore.set(structuredClone(DEFAULT_SETTINGS));
    const errors: unknown[] = [];
    const orig = console.error;
    console.error = (...a) => void errors.push(a);
    await loadSettings({ get: async () => Promise.reject("no rust"), set: backend.set });
    console.error = orig;
    expect(get(settingsLoaded)).toBe(true);
    expect(get(settingsStore).firstRunDone).toBe(true); // outside the app: no first-run screen
    expect(errors).toHaveLength(1);
  });

  it("the first-run flag is saved once and stays", async () => {
    expect(get(settingsStore).firstRunDone).toBe(false);
    expect(await updateSettings({ firstRunDone: true }, { backend })).toEqual({ ok: true });
    expect(saved).toHaveLength(1);
    expect(saved[0].firstRunDone).toBe(true);
    expect(get(settingsStore).firstRunDone).toBe(true);
  });

  it("saves a valid change and keeps the rest", async () => {
    const r = await updateSettings({ quick: b("K", { ctrl: false, alt: true }), panelPosition: "corner" }, { backend });
    expect(r.ok).toBe(true);
    expect(saved[0].quick.key).toBe("K");
    expect(saved[0].panel).toEqual(DEFAULT_SETTINGS.panel);
    expect(get(settingsStore).panelPosition).toBe("corner");
  });

  it("refuses a bad hotkey before asking Rust and leaves the settings as they were", async () => {
    const r = await updateSettings({ quick: DEFAULT_SETTINGS.panel }, { backend });
    expect(r).toEqual({ ok: false, error: "Quick check and Panel can't both be Ctrl+Shift+D." });
    expect(saved).toHaveLength(0);
    expect(get(settingsStore).quick).toEqual(DEFAULT_SETTINGS.quick);
    const r2 = await updateSettings({ quick: b("2") }, { backend, searchHotkeys: true });
    expect(r2.ok).toBe(false);
  });

  it("shows Rust's refusal and keeps the old settings", async () => {
    const failing: SettingsBackend = { get: backend.get, set: async () => Promise.reject("Quick check: nope") };
    expect(await updateSettings({ restoreClipboard: false }, { backend: failing })).toEqual({ ok: false, error: "Quick check: nope" });
    expect(get(settingsStore).restoreClipboard).toBe(true);
  });
});

describe("data and verdict status", () => {
  const snap = (validated: boolean, extra: Record<string, unknown> = {}) =>
    ({
      daily: {
        league: "Covens",
        crawl_date: "2026-11-23",
        validated,
        freshness: { characters_used: 12345, accounts_used: 9000, oldest_gear_days: 2, ...extra },
      },
      freshness: { age_days: 2, game_patch: "3.30.0.4.3", source: "network" },
    }) as never;

  it("lists league, crawl date, accounts, characters, coverage and patch", () => {
    const rows = Object.fromEntries(dataRows(snap(true, { ladder_coverage: 0.874 })).map((r) => [r.label, r.value]));
    expect(rows["League"]).toBe("Covens");
    expect(rows["Ladder data from"]).toBe("2026-11-23 (2 days ago)");
    expect(rows["Accounts"]).toBe("9,000");
    expect(rows["Characters"]).toBe("12,345");
    expect(rows["Ladder coverage"]).toBe("87 %");
    expect(rows["Game patch"]).toBe("3.30.0.4.3");
    expect(dataRows(null)).toEqual([]);
    expect(dataRows(snap(true)).some((r) => r.label === "Ladder coverage")).toBe(false);
  });

  it("says KEEP is never shown while the verdicts are not validated", () => {
    expect(verdictStatus(snap(false))).toEqual({
      validated: false,
      text: "Verdicts not validated yet. KEEP is never shown until validation.",
    });
    expect(verdictStatus(snap(true)).validated).toBe(true);
    const withClasses = snap(true) as { daily: { params: unknown } };
    withClasses.daily.params = { thresholds: { by_item_class: { ring: {}, amulet: {}, belt: {} } } };
    expect(verdictStatus(withClasses as never).text).toBe("Verdicts are validated for 3 item classes.");
    expect(verdictStatus(null).validated).toBe(false);
  });

  it("describes the last check", () => {
    const now = new Date("2026-12-23T12:00:00Z");
    expect(checkedLine(null, now)).toBe("Not checked yet.");
    expect(checkedLine("2026-12-23T11:59:50Z", now)).toBe("Checked just now.");
    expect(checkedLine("2026-12-23T11:30:00Z", now)).toBe("Checked 30 min ago.");
    expect(checkedLine("2026-12-23T08:00:00Z", now)).toBe("Checked 4 h ago.");
  });
});

describe("failed stash search hotkey message", () => {
  it("says why, and nothing for success or a double press", () => {
    expect(stashFailureText({ slot: 1, result: { status: "ok" } })).toBeNull();
    expect(stashFailureText({ slot: 1, result: { status: "throttled" } })).toBeNull();
    expect(stashFailureText({ slot: 1, result: { status: "not_foreground" } })).toBeNull();
    expect(stashFailureText({ slot: 2, result: { status: "refused", detail: "release Ctrl and Alt" } })).toBe(
      "Couldn't apply the search: release Ctrl and Alt",
    );
    expect(stashFailureText({ slot: 2, result: { status: "error" } })).toMatch(/Couldn't apply the search/);
  });
});

describe("stash service when Rust refuses the Ctrl+1..5 setting", () => {
  it("turns the setting back off and shows why", async () => {
    const { createStashService } = await import("../stash-search/service");
    const { MemoryPrefs } = await import("../stash-search/saved");
    const { snapshotSource } = await import("../snapshot/source");
    let refuse = false;
    const service = createStashService({
      storage: new MemoryPrefs(),
      actions: { publish: async () => (refuse ? Promise.reject("stash: Ctrl+1 to Ctrl+5 are used by your hotkeys") : undefined) },
      snapshot: snapshotSource,
    });
    await service.start();
    refuse = true;
    await service.update((p) => ({ ...p, hotkeys: true }));
    await vi.waitFor(() => expect(get(service.prefs).hotkeys).toBe(false));
    await vi.waitFor(() => expect(get(service.error)).toBe("Ctrl+1 to Ctrl+5 are used by your hotkeys"));
    service.stop();
  });
});
