import { derived, get, writable, type Readable } from "svelte/store";
import type { LoadedSnapshot } from "../snapshot/loader";
import { snapshotSource } from "../snapshot/source";
import { tauriPrefsStorage, tauriStashActions, type StashActions } from "./actions";
import { DEFAULT_PREFS, publishItems, rebuildAll, type PrefsStorage, type RebuiltSearch, type StashPrefs } from "./saved";

// The saved stash searches live here, not in the Stash search screen: Rust must have the list (overlay list,
// Ctrl+1..5) as soon as the app starts, whether or not that screen was ever opened. The screens read and change
// the preferences through this one service, so Data and settings and the Stash search screen share the same state.

export interface StashServiceDeps {
  storage: PrefsStorage;
  actions: Pick<StashActions, "publish">;
  snapshot: Readable<LoadedSnapshot | null>;
}

export function createStashService(deps: StashServiceDeps) {
  const prefs = writable<StashPrefs>({ ...DEFAULT_PREFS, searches: [] });
  const ready = writable(false);
  const error = writable("");
  let started = false;
  let published = "";
  const unsubs: (() => void)[] = [];

  /** Every saved search rebuilt from the current snapshot. */
  const rebuilt: Readable<RebuiltSearch[]> = derived([prefs, deps.snapshot], ([p, s]) => rebuildAll(p.searches, s));

  async function persist(next: StashPrefs): Promise<void> {
    try {
      await deps.storage.save(next);
      error.set("");
    } catch (e) {
      console.error("could not save the stash searches", e);
      error.set("Couldn't save your searches on this computer.");
    }
  }

  /** Changes the preferences and saves them. */
  async function update(change: (p: StashPrefs) => StashPrefs): Promise<void> {
    const next = change(get(prefs));
    prefs.set(next);
    await persist(next);
  }

  async function publish(): Promise<void> {
    const p = get(prefs);
    const items = publishItems(get(rebuilt));
    const key = JSON.stringify([items, p.overlayList, p.hotkeys]);
    if (key === published) return;
    published = key;
    try {
      await deps.actions.publish(items, p.overlayList, p.hotkeys);
    } catch (e) {
      published = "";
      console.error("could not publish the saved searches", e);
      // Rust refuses, for example, Ctrl+1..5 while the player's own hotkey is one of them: say why.
      const why = typeof e === "string" ? e.replace(/^stash: /, "") : "";
      error.set(why);
      // A refused Ctrl+1..5 stays off: the setting must not say "on" while Rust keeps it off.
      if (p.hotkeys && why) {
        void update((cur) => ({ ...cur, hotkeys: false })).then(() => error.set(why));
      }
    }
  }

  return {
    prefs: { subscribe: prefs.subscribe } as Readable<StashPrefs>,
    rebuilt,
    ready: { subscribe: ready.subscribe } as Readable<boolean>,
    error: { subscribe: error.subscribe } as Readable<string>,
    update,
    /** Loads the saved searches, then keeps Rust's copy and the stored "updated for patch" notes current. */
    async start(): Promise<void> {
      if (started) return;
      started = true;
      try {
        prefs.set(await deps.storage.load());
      } catch (e) {
        console.error("could not read the saved stash searches", e);
      }
      ready.set(true);
      unsubs.push(
        rebuilt.subscribe((r) => {
          // A rebuild that changed a string ("updated for patch") is written back once.
          const next = r.map((x) => x.saved);
          if (JSON.stringify(next) !== JSON.stringify(get(prefs).searches)) {
            void update((p) => ({ ...p, searches: next }));
          }
          void publish();
        }),
        prefs.subscribe(() => void publish()),
      );
    },
    stop() {
      for (const u of unsubs.splice(0)) u();
      started = false;
    },
  };
}

export type StashService = ReturnType<typeof createStashService>;

let shared: StashService | null = null;
/** The app's one service (created on first use). */
export function stashService(): StashService {
  shared ??= createStashService({ storage: tauriPrefsStorage, actions: tauriStashActions, snapshot: snapshotSource });
  return shared;
}
