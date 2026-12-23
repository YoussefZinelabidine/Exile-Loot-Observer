import { writable } from "svelte/store";

// Hotkey registration results from Rust (decision P4-2): another program (for example Awakened PoE Trade, which also
// binds Ctrl+D) can hold a key, and the player has to be told. Rust emits `elo://hotkey-status` to the main window
// whenever a registration attempt ends differently than the last one, and answers `overlay_hotkey_status` with the
// newest result per key (so a banner is not missed when the event came before the window listened).

export type HotkeyKey = "quick" | "panel" | "escape" | "search1" | "search2" | "search3" | "search4" | "search5";

export interface HotkeyStatus {
  key: HotkeyKey;
  /** The key combination as the player reads it, e.g. "Ctrl+D". */
  label: string;
  ok: boolean;
}

export const HOTKEY_STATUS_EVENT = "elo://hotkey-status";

/** What the screens read. Empty = nothing has been tried yet (hotkeys register when Path of Exile is in front). */
export const hotkeyStatus = writable<HotkeyStatus[]>([]);

/** The list with `next` replacing the older result of the same key. */
export function applyStatus(list: HotkeyStatus[], next: HotkeyStatus): HotkeyStatus[] {
  return [...list.filter((s) => s.key !== next.key), next];
}

export function failed(list: HotkeyStatus[]): HotkeyStatus[] {
  return list.filter((s) => !s.ok);
}

/** The banner for the main window, or null when every tried hotkey works. */
export function bannerText(list: HotkeyStatus[]): string | null {
  const bad = failed(list);
  if (bad.length === 0) return null;
  const main = bad.filter((s) => s.key !== "escape");
  const parts: string[] = [];
  if (main.length > 0) {
    const names = main.map((s) => s.label).join(" and ");
    parts.push(
      `${names} ${main.length === 1 ? "is" : "are"} already used by another program, for example Awakened PoE Trade. Close it or change ELO's hotkey in Data and settings.`,
    );
  }
  if (bad.some((s) => s.key === "escape")) {
    parts.push("Esc is used by another program, so ELO can't close its panel with Esc. Close that program.");
  }
  return parts.join(" ");
}

/** One line per hotkey for Data and settings. */
export function settingsLines(
  list: HotkeyStatus[],
  labels: { quick: string; panel: string } = { quick: "Ctrl+D", panel: "Ctrl+Shift+D" },
): { label: string; text: string; ok: boolean | null }[] {
  const defaults: [HotkeyKey, string][] = [
    ["quick", labels.quick],
    ["panel", labels.panel],
  ];
  const rows = defaults.map(([key, label]) => {
    const s = list.find((x) => x.key === key);
    if (!s) return { label, text: "Not tried yet. ELO registers it when Path of Exile is in front.", ok: null };
    return s.ok
      ? { label, text: "Working.", ok: true as const }
      : { label, text: "Used by another program. Close it or change the hotkey.", ok: false as const };
  });
  const esc = list.find((x) => x.key === "escape");
  // Ctrl+1..5 (stash searches) only show up once the player turned them on.
  for (const s of list.filter((x) => x.key.startsWith("search")).sort((a, b) => a.key.localeCompare(b.key))) {
    rows.push(
      s.ok
        ? { label: s.label, text: "Working (applies a saved stash search).", ok: true as const }
        : { label: s.label, text: "Used by another program. Close it or turn the stash search hotkeys off.", ok: false as const },
    );
  }
  if (esc && !esc.ok) rows.push({ label: "Esc", text: "Used by another program, so Esc can't close the panel.", ok: false });
  return rows;
}

/** Subscribes to Rust; returns the function that stops listening. Outside the Tauri app nothing happens. */
export async function startHotkeyStatus(): Promise<() => void> {
  try {
    const { invoke } = await import("@tauri-apps/api/core");
    const { listen } = await import("@tauri-apps/api/event");
    const seen = new Set<string>();
    const off = await listen<HotkeyStatus>(HOTKEY_STATUS_EVENT, (e) => {
      seen.add(e.payload.key);
      hotkeyStatus.update((l) => applyStatus(l, e.payload));
    });
    try {
      const now = await invoke<HotkeyStatus[]>("overlay_hotkey_status");
      // An event is newer than the reply, so the reply only fills keys no event has reported.
      hotkeyStatus.update((l) => now.filter((s) => !seen.has(s.key)).reduce(applyStatus, l));
    } catch {
      // not on Windows: there are no hotkeys
    }
    return off;
  } catch {
    return () => {};
  }
}
