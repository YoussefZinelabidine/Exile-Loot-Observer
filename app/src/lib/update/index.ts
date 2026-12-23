import { check } from "@tauri-apps/plugin-updater";
import { relaunch } from "@tauri-apps/plugin-process";
import { writable } from "svelte/store";

// App updates (job P4-F5). The main window asks GitHub Releases (the endpoint in tauri.conf.json) 30 s after start
// and every 6 hours. Nothing is installed without a click on "Install and restart". A failed check is silent except
// for one line in Data and settings.

export type UpdateState =
  | { kind: "idle" }
  | { kind: "checking" }
  | { kind: "none"; checkedAt: string }
  | { kind: "available"; version: string }
  | { kind: "installing"; version: string }
  | { kind: "error"; message: string; checkedAt: string };

export interface PendingUpdate {
  version: string;
  downloadAndInstall(): Promise<void>;
}

export interface UpdateBackend {
  check(): Promise<PendingUpdate | null>;
  relaunch(): Promise<void>;
}

export const tauriUpdateBackend: UpdateBackend = {
  check: async () => {
    const u = await check();
    return u ? { version: u.version, downloadAndInstall: () => u.downloadAndInstall() } : null;
  },
  relaunch: () => relaunch(),
};

export const START_DELAY_MS = 30_000;
export const CHECK_INTERVAL_MS = 6 * 60 * 60 * 1000;

export function createUpdater(backend: UpdateBackend = tauriUpdateBackend, now: () => Date = () => new Date()) {
  const state = writable<UpdateState>({ kind: "idle" });
  let current: UpdateState = { kind: "idle" };
  let pending: PendingUpdate | null = null;
  const set = (s: UpdateState) => {
    current = s;
    state.set(s);
  };

  /** One check. Does nothing while an install runs; an update found earlier stays offered if a later check fails. */
  async function checkNow(): Promise<void> {
    if (current.kind === "checking" || current.kind === "installing") return;
    const before = current;
    set({ kind: "checking" });
    try {
      const u = await backend.check();
      pending = u;
      set(u ? { kind: "available", version: u.version } : { kind: "none", checkedAt: now().toISOString() });
    } catch (e) {
      console.error("update check failed", e);
      set(
        before.kind === "available"
          ? before
          : { kind: "error", message: "Couldn't check for updates.", checkedAt: now().toISOString() },
      );
    }
  }

  /** The player clicked "Install and restart". */
  async function install(): Promise<void> {
    if (current.kind !== "available" || !pending) return;
    const { version } = current;
    const u = pending;
    set({ kind: "installing", version });
    try {
      await u.downloadAndInstall();
      await backend.relaunch();
    } catch (e) {
      console.error("update install failed", e);
      set({ kind: "error", message: "Couldn't install the update. Try again later.", checkedAt: now().toISOString() });
    }
  }

  /** First check after `delayMs`, then every `intervalMs`. Returns a stop function. */
  function start(delayMs = START_DELAY_MS, intervalMs = CHECK_INTERVAL_MS): () => void {
    let interval: ReturnType<typeof setInterval> | undefined;
    const first = setTimeout(() => {
      void checkNow();
      interval = setInterval(() => void checkNow(), intervalMs);
    }, delayMs);
    return () => {
      clearTimeout(first);
      if (interval) clearInterval(interval);
    };
  }

  return { state: { subscribe: state.subscribe }, checkNow, install, start };
}

export type Updater = ReturnType<typeof createUpdater>;

let shared: Updater | null = null;
/** The app's one updater (main window only). */
export function updater(): Updater {
  shared ??= createUpdater();
  return shared;
}

/** The line in Data and settings. */
export function updateLine(s: UpdateState): string {
  switch (s.kind) {
    case "idle":
      return "Updates are checked 30 seconds after start and every 6 hours.";
    case "checking":
      return "Checking for updates…";
    case "none":
      return "ELO is up to date.";
    case "available":
      return `Update available: v${s.version}.`;
    case "installing":
      return `Installing v${s.version}…`;
    case "error":
      return s.message;
  }
}
