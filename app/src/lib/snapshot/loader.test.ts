import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { gzipSync } from "node:zlib";
import { describe, expect, it } from "vitest";
import { createSnapshotLoader, FetchError, type RefreshResult } from "./loader";
import { parseManifest } from "./manifest";
import { MemoryStorage } from "./storage";
import { startSnapshotUpdates } from "./scheduler";
import type { DailyFile, PatchFile } from "./types";

const fixtures = fileURLToPath(new URL("../../../../shared/fixtures/snapshot/", import.meta.url));
const basePatch: PatchFile = JSON.parse(readFileSync(fixtures + "patch.json", "utf8"));
const baseDaily: DailyFile = JSON.parse(readFileSync(fixtures + "daily.json", "utf8"));

const BASE = "https://example.test/elo-data/releases/download/snapshot";
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x));

interface Published {
  files: Map<string, Uint8Array>; // asset name -> bytes, including manifest.json
}

/** Builds a published release (manifest + gzip files) the way the publisher does: compact JSON, gzip. */
function publish(patch: PatchFile, daily: DailyFile, opts: { manifest?: (m: any) => void } = {}): Published {
  const enc = (o: unknown) => Buffer.from(JSON.stringify(o), "utf8");
  const gz = (o: unknown) => new Uint8Array(gzipSync(enc(o), { level: 9 }));
  const entry = (kind: "patch" | "daily", name: string, obj: unknown, extra: object) => {
    const bytes = gz(obj);
    return {
      bytes: { name, data: bytes },
      meta: {
        kind,
        name,
        schema_version: 1,
        sha256: createHash("sha256").update(bytes).digest("hex"),
        bytes: bytes.length,
        uncompressed_bytes: enc(obj).length,
        ...extra,
      },
    };
  };
  const p = entry("patch", `patch-${patch.game_patch}.json.gz`, patch, { game_patch: patch.game_patch });
  const d = entry("daily", `daily-${daily.crawl_date}.json.gz`, daily, { crawl_date: daily.crawl_date });
  const manifest: any = {
    schema: "elo.manifest",
    schema_version: 1,
    published_at: "2026-11-23T05:10:00Z",
    league: "Covens",
    min_app_version: "0.0.1",
    files: [p.meta, d.meta],
    some_future_field: { ignored: true },
  };
  opts.manifest?.(manifest);
  return {
    files: new Map<string, Uint8Array>([
      ["manifest.json", new Uint8Array(enc(manifest))],
      [p.bytes.name, p.bytes.data],
      [d.bytes.name, d.bytes.data],
    ]),
  };
}

function setup(
  initial: Published | null,
  opts: { baseUrl?: string; appVersion?: string; storage?: MemoryStorage } = {},
) {
  const state = { server: initial, offline: false, serverRefuses: false, requests: [] as string[] };
  const storage = opts.storage ?? new MemoryStorage();
  const loader = createSnapshotLoader({
    baseUrl: opts.baseUrl ?? BASE,
    appVersion: opts.appVersion ?? "0.0.1",
    storage,
    now: () => new Date("2026-11-25T12:00:00Z"),
    fetchBytes: async (url) => {
      state.requests.push(url.slice(BASE.length + 1));
      if (state.serverRefuses) throw new FetchError("HTTP 404", "server");
      if (state.offline || !state.server) throw new Error("offline");
      const bytes = state.server.files.get(url.slice(BASE.length + 1));
      if (!bytes) throw new Error("404");
      return bytes;
    },
  });
  return { state, storage, loader };
}

/** Cache file name of a published asset: its SHA-256 (see cacheName). */
const sha = (b: Uint8Array) => createHash("sha256").update(b).digest("hex");
const cn = (p: Published, asset: string) => `${sha(p.files.get(asset)!)}.json.gz`;
const cachedNames = (p: Published, ...assets: string[]) => ["manifest.json", ...assets.map((a) => cn(p, a))].sort();

const newDaily = (date: string, patchRef = baseDaily.patch_ref): DailyFile => ({
  ...clone(baseDaily),
  crawl_date: date,
  patch_ref: patchRef,
});

describe("snapshot loader", () => {
  it("first run downloads manifest and both files and exposes freshness", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    const r = await loader.refresh();
    expect(r.status).toBe("updated");
    expect(state.requests).toEqual(["manifest.json", "patch-3.30.0.4.3.json.gz", "daily-2026-11-23.json.gz"]);
    expect(r.snapshot?.patch.game_patch).toBe("3.30.0.4.3");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
    expect(r.snapshot?.freshness).toMatchObject({
      league: "Covens",
      game_patch: "3.30.0.4.3",
      crawl_date: "2026-11-23",
      age_days: 2,
      source: "network",
    });
    expect((await storage.list()).sort()).toEqual(
      cachedNames(state.server!, "daily-2026-11-23.json.gz", "patch-3.30.0.4.3.json.gz"),
    );
  });

  it("manifest unchanged: nothing but the manifest is downloaded", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.requests.length = 0;
    const r = await loader.refresh();
    expect(r.status).toBe("unchanged");
    expect(state.requests).toEqual(["manifest.json"]);
    expect(r.snapshot).not.toBeNull();
  });

  it("one file changed: only that file is downloaded, the old one is removed", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.server = publish(basePatch, newDaily("2026-11-24"));
    state.requests.length = 0;
    const r = await loader.refresh();
    expect(r.status).toBe("updated");
    expect(state.requests).toEqual(["manifest.json", "daily-2026-11-24.json.gz"]);
    expect(r.downloaded).toEqual(["daily-2026-11-24.json.gz"]);
    expect((await storage.list()).sort()).toEqual(
      cachedNames(state.server!, "daily-2026-11-24.json.gz", "patch-3.30.0.4.3.json.gz"),
    );
  });

  it("a new patch with a matching daily replaces both (latest pair only)", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    const patch2 = { ...clone(basePatch), game_patch: "3.31.0.0.0" };
    state.server = publish(patch2, newDaily("2026-11-24", "3.31.0.0.0"));
    const r = await loader.refresh();
    expect(r.status).toBe("updated");
    expect(r.snapshot?.patch.game_patch).toBe("3.31.0.0.0");
    expect((await storage.list()).sort()).toEqual(
      cachedNames(state.server!, "daily-2026-11-24.json.gz", "patch-3.31.0.0.0.json.gz"),
    );
  });

  it("bad checksum: the old copy is kept and nothing is written", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    const next = publish(basePatch, newDaily("2026-11-24"));
    const bad = new Uint8Array(next.files.get("daily-2026-11-24.json.gz")!);
    bad[bad.length - 9] ^= 0xff;
    next.files.set("daily-2026-11-24.json.gz", bad);
    state.server = next;
    const before = (await storage.list()).sort();
    const r = await loader.refresh();
    expect(r.status).toBe("checksum_mismatch");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
    expect((await storage.list()).sort()).toEqual(before);
  });

  it("unknown manifest schema_version: keeps the old copy and asks for an app update", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.server = publish(basePatch, newDaily("2026-11-24"), { manifest: (m) => (m.schema_version = 2) });
    const r = await loader.refresh();
    expect(r.status).toBe("app_update_required");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
  });

  it("unknown file schema_version, and min_app_version above the app: update required", async () => {
    const a = setup(publish(basePatch, baseDaily, { manifest: (m) => (m.files[1].schema_version = 2) }));
    expect((await a.loader.refresh()).status).toBe("app_update_required");
    const b = setup(publish(basePatch, baseDaily, { manifest: (m) => (m.min_app_version = "0.2.0") }));
    expect((await b.loader.refresh()).status).toBe("app_update_required");
    const c = setup(publish(basePatch, baseDaily, { manifest: (m) => (m.min_app_version = "0.2.0") }), {
      appVersion: "0.10.0",
    });
    expect((await c.loader.refresh()).status).toBe("updated");
  });

  it("a file whose own schema_version is unknown asks for an app update", async () => {
    const daily = { ...newDaily("2026-11-24"), schema_version: 2 } as unknown as DailyFile;
    const { loader } = setup(publish(basePatch, daily));
    expect((await loader.refresh()).status).toBe("app_update_required");
  });

  it("offline: the cached copy is used; with no cache the snapshot is null", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.offline = true;
    const r = await loader.refresh();
    expect(r.status).toBe("offline");
    expect(r.snapshot?.freshness.source).toBe("cache");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");

    const empty = setup(null);
    const r2 = await empty.loader.refresh();
    expect(r2.status).toBe("offline");
    expect(r2.snapshot).toBeNull();
  });

  it("offline halfway through (manifest ok, file fails): the old copy is kept", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    const next = publish(basePatch, newDaily("2026-11-24"));
    next.files.delete("daily-2026-11-24.json.gz");
    state.server = next;
    const before = (await storage.list()).sort();
    const r = await loader.refresh();
    expect(r.status).toBe("offline");
    expect((await storage.list()).sort()).toEqual(before);
  });

  it("patch/daily mismatch: the old pair is kept", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.server = publish(basePatch, newDaily("2026-11-24", "3.99.0.0.0"));
    const r = await loader.refresh();
    expect(r.status).toBe("invalid_data");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
  });

  it("a new patch whose cached daily no longer matches is rejected", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    // Server publishes a new patch but still lists the old daily (patch_ref 3.30...).
    const patch2 = { ...clone(basePatch), game_patch: "3.31.0.0.0" };
    const next = publish(patch2, baseDaily);
    state.server = next;
    const r = await loader.refresh();
    expect(r.status).toBe("invalid_data");
    expect(r.snapshot?.patch.game_patch).toBe("3.30.0.4.3");
  });

  it("unzipped size not matching the manifest is invalid (zip-bomb guard)", async () => {
    const { loader } = setup(publish(basePatch, baseDaily, { manifest: (m) => (m.files[0].uncompressed_bytes = 10) }));
    expect((await loader.refresh()).status).toBe("invalid_data");
  });

  it("no data source configured: loader disabled, no request made", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily), { baseUrl: "" });
    const r = await loader.refresh();
    expect(r.status).toBe("no_data_source");
    expect(r.snapshot).toBeNull();
    expect(state.requests).toEqual([]);
  });

  it("ignores unknown fields in manifest and files", async () => {
    const patch = { ...clone(basePatch), future_field: [1, 2, 3] } as PatchFile;
    const { loader } = setup(publish(patch, baseDaily));
    expect((await loader.refresh()).status).toBe("updated");
  });

  it("a damaged cached file is downloaded again", async () => {
    const { loader, state, storage } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    await storage.write(cn(state.server!, "daily-2026-11-23.json.gz"), new Uint8Array([1, 2, 3]));
    state.requests.length = 0;
    const r = await loader.refresh();
    expect(r.status).toBe("updated");
    expect(state.requests).toEqual(["manifest.json", "daily-2026-11-23.json.gz"]);
  });

  it("loadCached reads what was saved and returns null for nothing", async () => {
    const { loader, storage } = setup(publish(basePatch, baseDaily));
    expect(await loader.loadCached()).toBeNull();
    await loader.refresh();
    expect((await loader.loadCached())?.daily.crawl_date).toBe("2026-11-23");
    await storage.remove("manifest.json");
    expect(await loader.loadCached()).toBeNull();
  });
});

/** Storage that fails on demand. */
class FlakyStorage extends MemoryStorage {
  failRead: ((name: string) => boolean) | null = null;
  failWrite: ((name: string) => boolean) | null = null;
  async read(name: string) {
    if (this.failRead?.(name)) throw new Error("disk read error");
    return super.read(name);
  }
  async write(name: string, bytes: Uint8Array) {
    if (this.failWrite?.(name)) throw new Error("disk full");
    return super.write(name, bytes);
  }
}

describe("manifest typing and unknown kinds", () => {
  it("wrong-typed fields give invalid_data, never a throw", async () => {
    const mutations: ((m: any) => void)[] = [
      (m) => (m.min_app_version = 5),
      (m) => (m.published_at = 12),
      (m) => (m.league = null),
      (m) => (m.files = "nope"),
      (m) => (m.files[0].sha256 = 123),
      (m) => (m.files[1].bytes = "big"),
      (m) => (m.files[0] = null),
      (m) => (m.files[0].name = "../evil.json.gz"),
    ];
    for (const mutate of mutations) {
      const { loader } = setup(publish(basePatch, baseDaily, { manifest: mutate }));
      const r = await loader.refresh();
      expect(r.status).toBe("invalid_data");
    }
  });

  it("parseManifest rejects a non-string min_app_version", () => {
    const m = JSON.parse(new TextDecoder().decode(publish(basePatch, baseDaily).files.get("manifest.json")!));
    expect(() => parseManifest({ ...m, min_app_version: 1 })).toThrow();
    expect(parseManifest({ ...m, min_app_version: undefined }).patch.kind).toBe("patch");
  });

  it("skips entries of an unknown kind but still needs one patch and one daily", async () => {
    const extra = { kind: "widget", name: "widget.json.gz", garbage: true };
    const notObject = setup(publish(basePatch, baseDaily, { manifest: (m) => m.files.push(extra, 42) }));
    expect((await notObject.loader.refresh()).status).toBe("invalid_data"); // 42 is not an entry at all
    const skipped = setup(publish(basePatch, baseDaily, { manifest: (m) => m.files.push(extra) }));
    expect((await skipped.loader.refresh()).status).toBe("updated");
    const missing = setup(publish(basePatch, baseDaily, { manifest: (m) => (m.files = [m.files[0], extra]) }));
    expect((await missing.loader.refresh()).status).toBe("invalid_data");
  });
});

describe("storage errors and safe activation", () => {
  it("refresh always resolves: a failing cache read gives storage_error", async () => {
    const storage = new FlakyStorage();
    const { loader } = setup(publish(basePatch, baseDaily), { storage });
    storage.failRead = () => true;
    const r = await loader.refresh();
    expect(r.status).toBe("storage_error");
    expect(r.snapshot).toBeNull();
  });

  it("a failing write keeps the previous copy", async () => {
    const storage = new FlakyStorage();
    const { loader, state } = setup(publish(basePatch, baseDaily), { storage });
    await loader.refresh();
    state.server = publish(basePatch, newDaily("2026-11-24"));
    storage.failWrite = () => true;
    const r = await loader.refresh();
    expect(r.status).toBe("storage_error");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
  });

  it("a reused file name with new content never damages the old copy (manifest write fails)", async () => {
    const storage = new FlakyStorage();
    const { loader, state } = setup(publish(basePatch, baseDaily), { storage });
    await loader.refresh();
    // Same asset name, different bytes.
    const patch2 = { ...clone(basePatch), built_at: "2030-01-01T00:00:00Z" } as PatchFile;
    const next = publish(patch2, baseDaily);
    expect(next.files.get("patch-3.30.0.4.3.json.gz")).not.toEqual(state.server!.files.get("patch-3.30.0.4.3.json.gz"));
    state.server = next;
    storage.failWrite = (name) => name === "manifest.json"; // crash right before the commit
    const r = await loader.refresh();
    expect(r.status).toBe("storage_error");
    expect(r.snapshot?.patch.built_at).toBe(basePatch.built_at); // the old, still-verified copy
    expect((await loader.loadCached())?.patch.built_at).toBe(basePatch.built_at);
    // and the update goes through once storage works again
    storage.failWrite = null;
    expect((await loader.refresh()).status).toBe("updated");
    expect((await loader.loadCached())?.patch.built_at).toBe("2030-01-01T00:00:00Z");
  });
});

describe("server errors, dates and older dailies", () => {
  it("server_error (404 / refused) is distinct from offline and keeps the cache", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.serverRefuses = true;
    const r = await loader.refresh();
    expect(r.status).toBe("server_error");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-23");
  });

  it("a garbage crawl_date is invalid_data", async () => {
    for (const bad of ["yesterday", "2026-13-45", "", "2026-11-2", "2026-02-30", "2026-04-31"]) {
      const daily = { ...newDaily("2026-11-24"), crawl_date: bad } as DailyFile;
      const { loader } = setup(publish(basePatch, daily));
      expect((await loader.refresh()).status).toBe("invalid_data");
    }
  });

  it("an older daily file than the cached one is accepted (deliberate rollback, decision P2-28)", async () => {
    const { loader, state } = setup(publish(basePatch, baseDaily));
    await loader.refresh();
    state.server = publish(basePatch, newDaily("2026-11-20"));
    const r = await loader.refresh();
    expect(r.status).toBe("updated");
    expect(r.snapshot?.daily.crawl_date).toBe("2026-11-20");
  });
});

describe("update scheduler: stop and in-flight runs", () => {
  const result: RefreshResult = { status: "unchanged", message: "", snapshot: null, downloaded: [] };

  it("runNow during a run returns the run in flight", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => (release = r));
    let calls = 0;
    const u = startSnapshotUpdates({
      refresh: async () => {
        calls++;
        await gate;
        return result;
      },
      onResult: () => {},
      setTimer: () => 1,
      clearTimer: () => {},
    });
    const again = u.runNow();
    expect(calls).toBe(1);
    release();
    await again;
    await u.runNow();
    expect(calls).toBe(2);
  });

  it("does not call onResult after stop()", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => (release = r));
    const seen: string[] = [];
    const u = startSnapshotUpdates({
      refresh: async () => {
        await gate;
        return result;
      },
      onResult: (r) => seen.push(r.status),
      setTimer: () => 1,
      clearTimer: () => {},
    });
    u.stop();
    release();
    await new Promise((r) => setTimeout(r, 0));
    expect(seen).toEqual([]);
  });
});

describe("update scheduler", () => {
  it("runs at start and on each tick, never overlapping", async () => {
    let calls = 0;
    let release: () => void = () => {};
    const gate = new Promise<void>((r) => (release = r));
    let tick: () => void = () => {};
    const results: string[] = [];
    const u = startSnapshotUpdates({
      refresh: async () => {
        calls++;
        if (calls === 1) await gate;
        return { status: "unchanged", message: "", snapshot: null, downloaded: [] };
      },
      onResult: (r) => results.push(r.status),
      setTimer: (fn) => {
        tick = fn;
        return 1;
      },
      clearTimer: () => {},
    });
    expect(calls).toBe(1);
    tick(); // first run still in progress
    expect(calls).toBe(1);
    release();
    await new Promise((r) => setTimeout(r, 0));
    tick();
    await new Promise((r) => setTimeout(r, 0));
    expect(calls).toBe(2);
    expect(results).toHaveLength(2);
    u.stop();
    tick();
    expect(calls).toBe(2);
  });
});
