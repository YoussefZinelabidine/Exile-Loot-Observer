import { get } from "svelte/store";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createUpdater, updateLine, type PendingUpdate, type UpdateBackend } from "./index";

const NOW = () => new Date("2026-12-23T12:00:00Z");
function backend(over: Partial<UpdateBackend> = {}) {
  const log: string[] = [];
  const installs: string[] = [];
  const update: PendingUpdate = { version: "0.2.0", downloadAndInstall: async () => void installs.push("install") };
  const b: UpdateBackend = {
    check: async () => (log.push("check"), update),
    relaunch: async () => void log.push("relaunch"),
    ...over,
  };
  return { b, log, installs };
}

afterEach(() => vi.useRealTimers());

describe("updater", () => {
  it("finds an update and offers it; nothing is installed by itself", async () => {
    const { b, installs } = backend();
    const u = createUpdater(b, NOW);
    await u.checkNow();
    expect(get(u.state)).toEqual({ kind: "available", version: "0.2.0" });
    expect(installs).toHaveLength(0);
  });

  it("reports up to date", async () => {
    const u = createUpdater(backend({ check: async () => null }).b, NOW);
    await u.checkNow();
    expect(get(u.state).kind).toBe("none");
    expect(updateLine(get(u.state))).toBe("ELO is up to date.");
  });

  it("installs on the click and then relaunches", async () => {
    const { b, log, installs } = backend();
    const u = createUpdater(b, NOW);
    await u.checkNow();
    await u.install();
    expect(installs).toEqual(["install"]);
    expect(log).toEqual(["check", "relaunch"]);
  });

  it("install does nothing without an offered update", async () => {
    const { b, installs } = backend();
    const u = createUpdater(b, NOW);
    await u.install();
    expect(installs).toHaveLength(0);
    expect(get(u.state).kind).toBe("idle");
  });

  it("a failed check is only a settings line; an offered update stays offered", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    let fail = false;
    const u = createUpdater(backend({ check: async () => (fail ? Promise.reject(new Error("offline")) : { version: "0.2.0", downloadAndInstall: async () => {} }) }).b, NOW);
    await u.checkNow();
    fail = true;
    await u.checkNow();
    expect(get(u.state)).toEqual({ kind: "available", version: "0.2.0" });
    const v = createUpdater(backend({ check: async () => Promise.reject(new Error("offline")) }).b, NOW);
    await v.checkNow();
    expect(get(v.state)).toMatchObject({ kind: "error", message: "Couldn't check for updates." });
    err.mockRestore();
  });

  it("a failed install shows a line and does not relaunch", async () => {
    const err = vi.spyOn(console, "error").mockImplementation(() => {});
    const { b, log } = backend();
    const u = createUpdater(
      { ...b, check: async () => ({ version: "0.2.0", downloadAndInstall: async () => Promise.reject(new Error("sig")) }) },
      NOW,
    );
    await u.checkNow();
    await u.install();
    expect(get(u.state)).toMatchObject({ kind: "error" });
    expect(log).not.toContain("relaunch");
    err.mockRestore();
  });

  it("checks 30 s after start and then every 6 hours, and can be stopped", async () => {
    vi.useFakeTimers();
    const { b } = backend({ check: async () => null });
    const u = createUpdater(b, NOW);
    const stop = u.start();
    await vi.advanceTimersByTimeAsync(29_000);
    expect(get(u.state).kind).toBe("idle");
    await vi.advanceTimersByTimeAsync(2_000);
    expect(get(u.state).kind).toBe("none");
    stop();
  });

  it("start schedules the repeats", async () => {
    vi.useFakeTimers();
    let n = 0;
    const u = createUpdater({ check: async () => (n++, null), relaunch: async () => {} }, NOW);
    const stop = u.start();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(n).toBe(1);
    await vi.advanceTimersByTimeAsync(6 * 3_600_000);
    expect(n).toBe(2);
    stop();
    await vi.advanceTimersByTimeAsync(12 * 3_600_000);
    expect(n).toBe(2);
  });
});
