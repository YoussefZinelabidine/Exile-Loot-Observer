import type { LoadedSnapshot } from "../snapshot/loader";
import { buildSearch, MAX_SEARCH_LENGTH, type BuiltSearch, type SearchSettings } from "./build";

// Saved searches (job P4-F3): up to five, across all item types. They keep the ticks and settings, never the
// string: the string is rebuilt from the current snapshot, and when it differs from the one the player last saw the
// search carries an "updated for patch" note.

/** A deep copy that also works on Svelte state proxies (structuredClone does not). */
export const plain = <T>(x: T): T => JSON.parse(JSON.stringify(x));

export const MAX_SAVED = 5;
export const MAX_NAME_LENGTH = 40;

export interface SavedSearch {
  id: string;
  name: string;
  settings: SearchSettings;
  /** The string the player last saw (or the last one rebuilt); used only to notice a change. */
  lastString: string | null;
  /** Set when a rebuild changed the string: the game patch it was rebuilt for. Cleared by `acknowledge`. */
  updatedForPatch: string | null;
  /** The game patch the string was last rebuilt for (to tell a patch change from a fix in ELO itself). */
  lastPatch?: string | null;
  /** True when the rebuild that set `updatedForPatch` came with a different game patch. */
  patchChanged?: boolean;
}

export type AddResult =
  | { kind: "added"; list: SavedSearch[] }
  | { kind: "replaced"; list: SavedSearch[] }
  /** Five are saved already: ask which one to replace (`list` is unchanged). */
  | { kind: "needs_replace"; list: SavedSearch[] };

export function cleanName(name: string, fallback: string): string {
  const n = name.replace(/[\u0000-\u001f]/g, " ").trim().slice(0, MAX_NAME_LENGTH);
  return n || fallback;
}

export function newId(list: SavedSearch[]): string {
  let n = list.length + 1;
  const ids = new Set(list.map((s) => s.id));
  while (ids.has(`s${n}`)) n++;
  return `s${n}`;
}

/** Adds a search; with five already saved, `replaceId` names the one to replace (without it: `needs_replace`). */
export function addSaved(
  list: SavedSearch[],
  entry: { name: string; settings: SearchSettings; lastString: string | null },
  replaceId?: string,
): AddResult {
  const name = cleanName(entry.name, "Saved search");
  const make = (id: string): SavedSearch => ({
    id,
    name,
    settings: plain(entry.settings),
    lastString: entry.lastString,
    updatedForPatch: null,
  });
  if (list.length < MAX_SAVED) return { kind: "added", list: [...list, make(newId(list))] };
  const at = list.findIndex((s) => s.id === replaceId);
  if (at < 0) return { kind: "needs_replace", list };
  const next = [...list];
  next[at] = make(list[at].id);
  return { kind: "replaced", list: next };
}

export function removeSaved(list: SavedSearch[], id: string): SavedSearch[] {
  return list.filter((s) => s.id !== id);
}

export function renameSaved(list: SavedSearch[], id: string, name: string): SavedSearch[] {
  return list.map((s) => (s.id === id ? { ...s, name: cleanName(name, s.name) } : s));
}

export interface RebuiltSearch {
  saved: SavedSearch;
  built: BuiltSearch | null;
}

/**
 * Rebuilds every saved search from the snapshot. A search whose string changed gets `updatedForPatch`; one whose item
 * type or build is gone from the snapshot (`built: null`) keeps its settings and is marked unavailable.
 * With no snapshot nothing changes.
 */
export function rebuildAll(list: SavedSearch[], snapshot: LoadedSnapshot | null): RebuiltSearch[] {
  return list.map((saved) => {
    if (!snapshot) return { saved, built: null };
    const { patch, daily } = snapshot;
    const known =
      patch.search_fragments[saved.settings.itemClass] && daily.demand[saved.settings.itemClass]?.[saved.settings.buildId];
    if (!known) return { saved, built: null };
    const built = buildSearch(patch, daily, saved.settings);
    const changed = saved.lastString !== null && saved.lastString !== built.search;
    return {
      built,
      saved: {
        ...saved,
        lastString: built.search,
        updatedForPatch: changed ? patch.game_patch : saved.updatedForPatch,
        lastPatch: patch.game_patch,
        patchChanged: changed ? !!saved.lastPatch && saved.lastPatch !== patch.game_patch : saved.patchChanged,
      },
    };
  });
}

/** The player has seen the new string (copied or applied it): drop the note. */
export function acknowledge(list: SavedSearch[], id: string): SavedSearch[] {
  return list.map((s) => (s.id === id && s.updatedForPatch ? { ...s, updatedForPatch: null } : s));
}

/** What the main window publishes to Rust: the name and the string (empty when it cannot be applied). */
export function publishItems(rebuilt: RebuiltSearch[]): { name: string; search: string }[] {
  return rebuilt.map(({ saved, built }) => ({
    name: saved.name,
    search: built && built.length > 0 && built.length <= MAX_SEARCH_LENGTH ? built.search : "",
  }));
}

/** What is kept on disk. */
export interface StashPrefs {
  searches: SavedSearch[];
  /** Ctrl+1 .. Ctrl+5 apply the saved searches (off by default). */
  hotkeys: boolean;
  /** The overlay's panel lists the saved searches (off by default). */
  overlayList: boolean;
}

export const DEFAULT_PREFS: StashPrefs = { searches: [], hotkeys: false, overlayList: false };

/** Reads what a store returned; anything malformed becomes the default (a damaged file never blocks the screen). */
export function parsePrefs(raw: unknown): StashPrefs {
  if (!raw || typeof raw !== "object") return { ...DEFAULT_PREFS, searches: [] };
  const r = raw as Record<string, unknown>;
  const searches = Array.isArray(r.searches) ? r.searches.filter(isSaved).slice(0, MAX_SAVED) : [];
  return { searches, hotkeys: r.hotkeys === true, overlayList: r.overlayList === true };
}

function isSaved(x: unknown): x is SavedSearch {
  if (!x || typeof x !== "object") return false;
  const s = x as SavedSearch;
  const st = s.settings;
  return (
    typeof s.id === "string" &&
    typeof s.name === "string" &&
    !!st &&
    typeof st.itemClass === "string" &&
    typeof st.buildId === "string" &&
    Array.isArray(st.selections) &&
    st.selections.every((a) => typeof a?.key === "string" && typeof a?.minRoll === "string") &&
    (st.mode === "any" || st.mode === "all" || st.mode === "atleast2") &&
    (s.lastString === null || typeof s.lastString === "string") &&
    (s.updatedForPatch === null || typeof s.updatedForPatch === "string")
  );
}

/** Where the prefs live. The real one is tauri-plugin-store; tests use memory. */
export interface PrefsStorage {
  load(): Promise<StashPrefs>;
  save(prefs: StashPrefs): Promise<void>;
}

export class MemoryPrefs implements PrefsStorage {
  constructor(public value: StashPrefs = { ...DEFAULT_PREFS, searches: [] }) {}
  async load() {
    return plain(this.value);
  }
  async save(p: StashPrefs) {
    this.value = plain(p);
  }
}
