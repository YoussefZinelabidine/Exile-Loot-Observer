import type { Manifest } from "./types.generated";

/** The only snapshot schema version this app reads. A different one means "update the app". */
export const SUPPORTED_SCHEMA_VERSION = 1;

export type ManifestEntry = Manifest.ELOSnapshotManifest["files"][number];

export interface ParsedManifest {
  raw: Manifest.ELOSnapshotManifest;
  patch: ManifestEntry;
  daily: ManifestEntry;
}

/** Thrown for a manifest or file written for another schema version. */
export class UnsupportedVersionError extends Error {}
/** Thrown for malformed data. */
export class InvalidDataError extends Error {}

const isObj = (x: unknown): x is Record<string, unknown> => typeof x === "object" && x !== null && !Array.isArray(x);
const NAME = /^[A-Za-z0-9._-]+\.json\.gz$/;
const SHA = /^[0-9a-f]{64}$/;

/** Light structural check of manifest.json. Unknown fields are ignored (readers are lenient). */
export function parseManifest(json: unknown): ParsedManifest {
  if (!isObj(json) || json.schema !== "elo.manifest") throw new InvalidDataError("not an ELO manifest");
  if (json.schema_version !== SUPPORTED_SCHEMA_VERSION) {
    throw new UnsupportedVersionError(`manifest schema_version ${String(json.schema_version)}`);
  }
  if (typeof json.published_at !== "string" || typeof json.league !== "string") {
    throw new InvalidDataError("manifest misses published_at or league");
  }
  if (json.min_app_version !== undefined && typeof json.min_app_version !== "string") {
    throw new InvalidDataError("min_app_version must be a string");
  }
  if (!Array.isArray(json.files)) throw new InvalidDataError("manifest has no files list");

  let patch: ManifestEntry | undefined;
  let daily: ManifestEntry | undefined;
  for (const f of json.files) {
    if (!isObj(f)) throw new InvalidDataError("bad file entry");
    // Forward compatible (decision P2-26): an entry of a kind this app does not know is skipped.
    if (f.kind !== "patch" && f.kind !== "daily") continue;
    if (f.schema_version !== SUPPORTED_SCHEMA_VERSION) {
      if (typeof f.schema_version === "number" && Number.isInteger(f.schema_version) && f.schema_version > 0) {
        throw new UnsupportedVersionError(`${String(f.name)} schema_version ${f.schema_version}`);
      }
      throw new InvalidDataError("bad schema_version in file entry");
    }
    if (
      typeof f.name !== "string" ||
      !NAME.test(f.name) ||
      typeof f.sha256 !== "string" ||
      !SHA.test(f.sha256) ||
      !Number.isInteger(f.bytes) ||
      (f.bytes as number) < 1 ||
      !Number.isInteger(f.uncompressed_bytes) ||
      (f.uncompressed_bytes as number) < 1
    ) {
      throw new InvalidDataError(`bad file entry ${String(f.name)}`);
    }
    const entry = f as unknown as ManifestEntry;
    if (f.kind === "patch") {
      if (patch) throw new InvalidDataError("two patch files");
      patch = entry;
    } else {
      if (daily) throw new InvalidDataError("two daily files");
      daily = entry;
    }
  }
  if (!patch || !daily) throw new InvalidDataError("manifest needs one patch and one daily file");
  return { raw: json as unknown as Manifest.ELOSnapshotManifest, patch, daily };
}

/** "1.2.3" style comparison; non-numeric parts count as 0. */
export function versionAtLeast(have: string, need: string): boolean {
  const a = have.split(".").map((x) => parseInt(x, 10) || 0);
  const b = need.split(".").map((x) => parseInt(x, 10) || 0);
  for (let i = 0; i < Math.max(a.length, b.length); i++) {
    const d = (a[i] ?? 0) - (b[i] ?? 0);
    if (d !== 0) return d > 0;
  }
  return true;
}
