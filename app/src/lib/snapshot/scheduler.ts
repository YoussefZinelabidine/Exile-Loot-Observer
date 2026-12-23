import type { RefreshResult } from "./loader";

/** Check on start-up and every 3 hours (owner decision P2-23). */
export const CHECK_INTERVAL_MS = 3 * 60 * 60 * 1000;

export interface UpdateOptions {
  refresh: () => Promise<RefreshResult>;
  onResult: (r: RefreshResult) => void;
  intervalMs?: number;
  /** Injected for tests. */
  setTimer?: (fn: () => void, ms: number) => unknown;
  clearTimer?: (id: unknown) => void;
}

/**
 * Runs `refresh` now and then on a fixed interval. Runs never overlap: `runNow()` during a run returns the
 * run in flight. After `stop()` no further run starts and `onResult` is not called any more.
 */
export function startSnapshotUpdates(opts: UpdateOptions): { runNow: () => Promise<void>; stop: () => void } {
  const setTimer = opts.setTimer ?? ((fn, ms) => setInterval(fn, ms));
  const clearTimer = opts.clearTimer ?? ((id) => clearInterval(id as ReturnType<typeof setInterval>));
  let inflight: Promise<void> | null = null;
  let stopped = false;

  const runNow = (): Promise<void> => {
    if (inflight) return inflight;
    if (stopped) return Promise.resolve();
    inflight = (async () => {
      try {
        const result = await opts.refresh();
        if (!stopped) opts.onResult(result);
      } catch (e) {
        // refresh() reports problems in its result; this only guards against a bug taking the timer down.
        console.error("snapshot refresh failed", e);
      } finally {
        inflight = null;
      }
    })();
    return inflight;
  };

  const id = setTimer(() => void runNow(), opts.intervalMs ?? CHECK_INTERVAL_MS);
  void runNow();
  return {
    runNow,
    stop: () => {
      stopped = true;
      clearTimer(id);
    },
  };
}
