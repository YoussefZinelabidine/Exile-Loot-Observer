import { writable } from "svelte/store";
import type { LoadedSnapshot, RefreshStatus } from "./loader";

/**
 * The snapshot the screens score against. null = "No data yet".
 * Filled by the update service (`startSnapshotService`, first from the saved copy, then after each check);
 * in development it can also be filled with the fixture snapshot by `loadDevFixtures` below.
 */
export const snapshotSource = writable<LoadedSnapshot | null>(null);

export interface SnapshotStatus {
  status: RefreshStatus | "not_started";
  message: string;
  /** ISO time of the last finished check, or null before the first one. */
  checkedAt: string | null;
}

/** What the last update check said (shown on the Data and settings screen). */
export const snapshotStatus = writable<SnapshotStatus>({ status: "not_started", message: "Not checked yet.", checkedAt: null });

/** Called by the loader wiring once real data is available. */
export function setSnapshot(s: LoadedSnapshot | null): void {
  snapshotSource.set(s);
}

/**
 * Development only: load shared/fixtures/snapshot. The branch is removed from production builds
 * (import.meta.env.DEV is false there), so the fixture files are never bundled.
 */
export async function loadDevFixtures(): Promise<void> {
  if (!import.meta.env.DEV) return;
  const { devSnapshot } = await import("./dev-fixtures");
  snapshotSource.set(devSnapshot());
}
