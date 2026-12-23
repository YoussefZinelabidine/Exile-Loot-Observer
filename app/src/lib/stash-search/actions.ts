import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { load } from "@tauri-apps/plugin-store";
import { parsePrefs, type PrefsStorage, type StashPrefs } from "./saved";

// The stash search screen's contact with the operating system. Everything goes through Rust (clipboard, game
// keys) or the store plugin (saved searches); the web layer never touches the clipboard.

export type ApplyResult =
  | { status: "ok" }
  | { status: "not_foreground" }
  | { status: "throttled" }
  | { status: "refused"; detail: string }
  | { status: "error"; detail: string };

export interface StashActions {
  copy(text: string): Promise<void>;
  /** Tells Rust the saved searches (for the overlay list and Ctrl+1..5) and the two settings. */
  publish(items: { name: string; search: string }[], overlayList: boolean, hotkeys: boolean): Promise<void>;
}

export const tauriStashActions: StashActions = {
  copy: (text) => invoke<void>("stash_copy_text", { text }),
  publish: (items, showInOverlay, hotkeys) => invoke<void>("stash_publish", { items, showInOverlay, hotkeys }),
};

export const applyMessage = (r: ApplyResult): string => {
  switch (r.status) {
    case "ok":
      return "Applied in game.";
    case "not_foreground":
      return "Path of Exile has to be the window in front. Use the in-game list or the hotkeys, or click back into the game first.";
    case "throttled":
      return "Too soon after the last game action. Try again in a moment.";
    case "refused":
    case "error":
      return `Couldn't apply: ${r.detail}`;
  }
};

const FILE = "stash-searches.json";

export const tauriPrefsStorage: PrefsStorage = {
  async load() {
    const store = await load(FILE, { autoSave: false, defaults: {} });
    return parsePrefs(await store.get("prefs"));
  },
  async save(prefs: StashPrefs) {
    const store = await load(FILE, { autoSave: false, defaults: {} });
    await store.set("prefs", prefs);
    await store.save();
  },
};

/** The overlay window's side: the list of saved searches Rust holds, and the click that applies one. */
export interface OverlayStashList {
  show: boolean;
  items: { slot: number; name: string; usable: boolean }[];
}

export const tauriOverlayStash = {
  get: () => invoke<OverlayStashList>("overlay_stash_list"),
  apply: (slot: number) => invoke<ApplyResult>("stash_apply_saved", { slot }),
  onChange(cb: (l: OverlayStashList) => void): () => void {
    let off: (() => void) | null = null;
    let cancelled = false;
    void listen<OverlayStashList>("elo://stash-list", (e) => cb(e.payload))
      .then((un) => (cancelled ? un() : (off = un)))
      .catch(() => {});
    return () => {
      cancelled = true;
      off?.();
    };
  },
};
