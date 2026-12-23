import { gunzip, sha256Hex, utf8 } from "./bytes";
import {
  InvalidDataError,
  parseManifest,
  SUPPORTED_SCHEMA_VERSION,
  UnsupportedVersionError,
  versionAtLeast,
  type ManifestEntry,
  type ParsedManifest,
} from "./manifest";
import { warmMatchers } from "../parser/translations";
import type { SnapshotStorage } from "./storage";
import type { DailyFile, PatchFile } from "./types";

export const MANIFEST_FILE = "manifest.json";

/**
 * Thrown by `fetchBytes`. `server` = the server answered but refused (HTTP error, URL not allowed, file too large):
 * retrying later will not help until the publisher fixes it. `network` (or any other error) = not reachable.
 */
export class FetchError extends Error {
  constructor(
    message: string,
    readonly kind: "server" | "network",
  ) {
    super(message);
  }
}

export interface LoaderDeps {
  /** Release download base, e.g. `https://github.com/<owner>/<repo>/releases/download/snapshot`. "" = disabled. */
  baseUrl: string;
  /** Downloads one URL and returns its bytes (the Rust command in the app). Rejects on any failure. */
  fetchBytes: (url: string) => Promise<Uint8Array>;
  storage: SnapshotStorage;
  /** The running app's version, compared with the manifest's `min_app_version`. */
  appVersion: string;
  now?: () => Date;
}

export interface Freshness {
  league: string;
  published_at: string;
  game_patch: string;
  crawl_date: string;
  /** Characters behind the ladder data (daily.freshness), when the file says. */
  characters_used?: number;
  /** Whole days since crawl_date (UTC), never negative. */
  age_days: number;
  /** When this copy was last confirmed against the server (or read from the cache). */
  checked_at: string;
  source: "network" | "cache";
}

export interface LoadedSnapshot {
  patch: PatchFile;
  daily: DailyFile;
  freshness: Freshness;
}

export type RefreshStatus =
  | "updated" // new files downloaded and activated
  | "unchanged" // manifest matches the cached copy: nothing downloaded
  | "offline" // server not reachable: cached copy kept
  | "server_error" // server reachable but refused (404, URL refused, too large): cached copy kept
  | "no_data_source" // no base URL configured: loader disabled
  | "app_update_required" // newer schema version or min_app_version: cached copy kept
  | "checksum_mismatch" // a download did not match the manifest: cached copy kept
  | "invalid_data" // malformed files or patch/daily mismatch: cached copy kept
  | "storage_error"; // the local cache could not be read or written: cached copy kept if it still loads

export interface RefreshResult {
  status: RefreshStatus;
  message: string;
  /** The copy to use now: the new one after "updated"/"unchanged", else the cached one (or null). */
  snapshot: LoadedSnapshot | null;
  /** Names of the files downloaded (the manifest is not listed). */
  downloaded: string[];
}

class ChecksumError extends Error {}
class StorageError extends Error {}

const MAX_UNCOMPRESSED = 64 * 1024 * 1024;
const CRAWL_DATE = /^\d{4}-\d{2}-\d{2}$/;

/** `YYYY-MM-DD` that is a real calendar day (2026-02-30 is not): the date must survive a round trip. */
function isRealDate(s: string): boolean {
  if (!CRAWL_DATE.test(s)) return false;
  const t = Date.parse(s + "T00:00:00Z");
  return Number.isFinite(t) && new Date(t).toISOString().slice(0, 10) === s;
}

const isObj = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);

/**
 * Files are cached under a name made from their SHA-256, so a new file never overwrites an old one with
 * different content, even if the publisher reuses a file name. The manifest is the single commit point.
 */
export const cacheName = (entry: { sha256: string }) => `${entry.sha256}.json.gz`;

export function createSnapshotLoader(deps: LoaderDeps) {
  const now = deps.now ?? (() => new Date());
  const base = deps.baseUrl.replace(/\/+$/, "");

  /** Storage calls whose failures are reported as `storage_error`. */
  const st = {
    read: async (name: string) => {
      try {
        return await deps.storage.read(name);
      } catch (e) {
        throw new StorageError(String(e));
      }
    },
    write: async (name: string, bytes: Uint8Array) => {
      try {
        await deps.storage.write(name, bytes);
      } catch (e) {
        throw new StorageError(String(e));
      }
    },
    list: async () => {
      try {
        return await deps.storage.list();
      } catch (e) {
        throw new StorageError(String(e));
      }
    },
  };

  /** sha256 and size against the manifest, gunzip within the declared size, parse JSON, check schema and version. */
  async function verifyFile(entry: ManifestEntry, bytes: Uint8Array): Promise<unknown> {
    if (bytes.length !== entry.bytes || (await sha256Hex(bytes)) !== entry.sha256) {
      throw new ChecksumError(`${entry.name} does not match the manifest`);
    }
    const raw = await gunzip(bytes, Math.min(entry.uncompressed_bytes, MAX_UNCOMPRESSED));
    if (raw.length !== entry.uncompressed_bytes) throw new InvalidDataError(`${entry.name}: unexpected unzipped size`);
    let json: unknown;
    try {
      json = JSON.parse(utf8(raw));
    } catch {
      throw new InvalidDataError(`${entry.name}: not valid JSON`);
    }
    const want = entry.kind === "patch" ? "elo.patch" : "elo.daily";
    if (!isObj(json) || json.schema !== want) throw new InvalidDataError(`${entry.name}: wrong file kind`);
    if (json.schema_version !== SUPPORTED_SCHEMA_VERSION) {
      throw new UnsupportedVersionError(`${entry.name} schema_version ${String(json.schema_version)}`);
    }
    // Just enough structure that the screens cannot crash on a malformed file.
    if (entry.kind === "patch") {
      const ok =
        typeof json.game_patch === "string" &&
        isObj(json.item_classes) &&
        isObj(json.bases) &&
        isObj(json.tier_sets) &&
        Array.isArray(json.translations);
      if (!ok) throw new InvalidDataError(`${entry.name}: malformed patch file`);
    } else {
      const ok =
        typeof json.patch_ref === "string" &&
        typeof json.league === "string" &&
        typeof json.crawl_date === "string" &&
        CRAWL_DATE.test(json.crawl_date) &&
        isRealDate(json.crawl_date) &&
        typeof json.validated === "boolean" &&
        isObj(json.params) &&
        isObj(json.demand) &&
        Array.isArray(json.build_nodes);
      if (!ok) throw new InvalidDataError(`${entry.name}: malformed daily file`);
    }
    return json;
  }

  async function verifyPair(
    m: ParsedManifest,
    bytesOf: (e: ManifestEntry) => Promise<Uint8Array | null>,
  ): Promise<{ patch: PatchFile; daily: DailyFile }> {
    const pb = await bytesOf(m.patch);
    const db = await bytesOf(m.daily);
    if (!pb || !db) throw new InvalidDataError("a snapshot file is missing");
    const patch = (await verifyFile(m.patch, pb)) as unknown as PatchFile;
    const daily = (await verifyFile(m.daily, db)) as unknown as DailyFile;
    // A daily file is only used with the patch file it names.
    // An OLDER daily file than the cached one is accepted on purpose (decision P2-28): the publisher can roll back.
    if (daily.patch_ref !== patch.game_patch) {
      throw new InvalidDataError(`daily file is for patch ${daily.patch_ref}, patch file is ${patch.game_patch}`);
    }
    warmMatchers(patch); // build the stat-text matchers now, so the first parse is not slow
    return { patch, daily };
  }

  function freshnessOf(m: ParsedManifest, daily: DailyFile, patch: PatchFile, source: Freshness["source"]): Freshness {
    const t = now();
    const crawl = Date.parse(daily.crawl_date + "T00:00:00Z"); // format checked in verifyFile
    return {
      league: m.raw.league,
      published_at: m.raw.published_at,
      game_patch: patch.game_patch,
      crawl_date: daily.crawl_date,
      characters_used: typeof daily.freshness?.characters_used === "number" ? daily.freshness.characters_used : undefined,
      age_days: Math.max(0, Math.floor((t.getTime() - crawl) / 86_400_000)),
      checked_at: t.toISOString(),
      source,
    };
  }

  /** The cached manifest; null if there is none or it is unreadable. Throws StorageError if storage fails. */
  async function readCachedManifest(): Promise<{ parsed: ParsedManifest; bytes: Uint8Array } | null> {
    const bytes = await st.read(MANIFEST_FILE);
    if (!bytes) return null;
    try {
      return { parsed: parseManifest(JSON.parse(utf8(bytes))), bytes };
    } catch {
      return null;
    }
  }

  /** The cached copy, verified again against its manifest. Never throws: null when there is none or it is damaged. */
  async function loadCached(): Promise<LoadedSnapshot | null> {
    try {
      const cached = await readCachedManifest();
      if (!cached) return null;
      const m = cached.parsed;
      const { patch, daily } = await verifyPair(m, (e) => st.read(cacheName(e)));
      return { patch, daily, freshness: freshnessOf(m, daily, patch, "cache") };
    } catch {
      return null;
    }
  }

  async function refresh(): Promise<RefreshResult> {
    try {
      return await refreshInner();
    } catch (e) {
      // Whatever went wrong, the caller gets a result and the cached copy.
      const storage = e instanceof StorageError;
      return {
        status: storage ? "storage_error" : "invalid_data",
        message: storage
          ? "The saved data on this computer could not be read or written."
          : "Something unexpected went wrong while updating the data. Keeping the saved data.",
        snapshot: await loadCached(),
        downloaded: [],
      };
    }
  }

  async function refreshInner(): Promise<RefreshResult> {
    const keep = async (status: RefreshStatus, message: string): Promise<RefreshResult> => ({
      status,
      message,
      snapshot: await loadCached(),
      downloaded: [],
    });
    const fetchFailed = (e: unknown) =>
      e instanceof FetchError && e.kind === "server"
        ? keep("server_error", "The data server refused the request. Using the data saved on this computer.")
        : keep("offline", "The data server could not be reached. Using the data saved on this computer.");

    if (!base) return keep("no_data_source", "No data source is configured, so no data updates are available.");

    // 1. manifest
    let manifestBytes: Uint8Array;
    try {
      manifestBytes = await deps.fetchBytes(`${base}/${MANIFEST_FILE}`);
    } catch (e) {
      return fetchFailed(e);
    }
    let manifest: ParsedManifest;
    try {
      manifest = parseManifest(JSON.parse(utf8(manifestBytes)));
    } catch (e) {
      if (e instanceof UnsupportedVersionError) {
        return keep("app_update_required", "The data needs a newer version of ELO. Please update the app.");
      }
      return keep("invalid_data", "The data manifest could not be read. Keeping the saved data.");
    }
    if (manifest.raw.min_app_version && !versionAtLeast(deps.appVersion, manifest.raw.min_app_version)) {
      return keep("app_update_required", "The data needs a newer version of ELO. Please update the app.");
    }

    // 2. which files changed (compared by SHA-256; the cached bytes are re-checked)
    const cached = await readCachedManifest();
    const changed: ManifestEntry[] = [];
    for (const entry of [manifest.patch, manifest.daily]) {
      const old = cached && (entry.kind === "patch" ? cached.parsed.patch : cached.parsed.daily);
      const have = old && old.sha256 === entry.sha256 ? await st.read(cacheName(entry)) : null;
      if (!have || have.length !== entry.bytes || (await sha256Hex(have)) !== entry.sha256) changed.push(entry);
    }

    // 3. download only those
    const downloaded = new Map<string, Uint8Array>(); // by cache name
    try {
      for (const entry of changed) downloaded.set(cacheName(entry), await deps.fetchBytes(`${base}/${entry.name}`));
    } catch (e) {
      return fetchFailed(e);
    }

    // 4. verify everything before touching the cache
    let pair: { patch: PatchFile; daily: DailyFile };
    try {
      pair = await verifyPair(manifest, async (e) => downloaded.get(cacheName(e)) ?? st.read(cacheName(e)));
    } catch (e) {
      if (e instanceof StorageError) throw e;
      if (e instanceof ChecksumError) {
        return keep("checksum_mismatch", "A downloaded data file was damaged. Keeping the saved data.");
      }
      if (e instanceof UnsupportedVersionError) {
        return keep("app_update_required", "The data needs a newer version of ELO. Please update the app.");
      }
      return keep("invalid_data", "The downloaded data was not usable. Keeping the saved data.");
    }

    // 5. activate: new files first (under content-based names, so nothing old is overwritten),
    //    then the manifest as the single commit point, then clean up. A crash or failure before the
    //    manifest write leaves the previous copy fully intact.
    for (const [name, bytes] of downloaded) await st.write(name, bytes);
    const sameManifest =
      cached !== null &&
      cached.bytes.length === manifestBytes.length &&
      cached.bytes.every((b, i) => b === manifestBytes[i]);
    if (!sameManifest) await st.write(MANIFEST_FILE, manifestBytes);
    const wanted = new Set([MANIFEST_FILE, cacheName(manifest.patch), cacheName(manifest.daily)]);
    try {
      for (const name of await st.list()) if (!wanted.has(name)) await deps.storage.remove(name);
    } catch {
      // Leftovers are harmless and are removed on the next run.
    }

    const snapshot: LoadedSnapshot = {
      ...pair,
      freshness: freshnessOf(manifest, pair.daily, pair.patch, "network"),
    };
    return changed.length === 0
      ? { status: "unchanged", message: "The data is up to date.", snapshot, downloaded: [] }
      : {
          status: "updated",
          message: "The data was updated.",
          snapshot,
          downloaded: changed.map((e) => e.name),
        };
  }

  return { refresh, loadCached };
}

export type SnapshotLoader = ReturnType<typeof createSnapshotLoader>;
