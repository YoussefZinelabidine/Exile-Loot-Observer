import { getVersion } from "@tauri-apps/api/app";
import { createSnapshotLoader, type RefreshResult } from "./loader";
import { startSnapshotUpdates } from "./scheduler";
import { setSnapshot, snapshotStatus } from "./source";
import { tauriFetchBytes, tauriSnapshotBaseUrl, TauriStorage } from "./tauri";

/** Puts the outcome of a check where the screens read it. A check without a copy never clears the one in use. */
export function publishResult(r: RefreshResult, now: () => Date = () => new Date()): void {
  if (r.snapshot) setSnapshot(r.snapshot);
  snapshotStatus.set({ status: r.status, message: r.message, checkedAt: now().toISOString() });
}

/**
 * App start-up: create the loader (Rust download + cache folder), check now and every 3 hours, and feed
 * the result into `snapshotSource`. Without a configured data source (or outside the Tauri app) the status
 * stays "no data source configured" and nothing is downloaded.
 */
export async function startSnapshotService(): Promise<{ stop: () => void }> {
  const baseUrl = await tauriSnapshotBaseUrl();
  let appVersion = "0.0.0";
  try {
    appVersion = await getVersion();
  } catch {
    // not running inside the Tauri app
  }
  const loader = createSnapshotLoader({
    baseUrl,
    fetchBytes: tauriFetchBytes,
    storage: new TauriStorage(),
    appVersion,
  });
  // Show the saved copy at once; the first network check can take a while (or fail when offline).
  const saved = await loader.loadCached();
  if (saved) setSnapshot(saved);
  return startSnapshotUpdates({ refresh: loader.refresh, onResult: (r) => publishResult(r) });
}
