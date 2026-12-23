import { invoke } from "@tauri-apps/api/core";
import { FetchError } from "./loader";
import type { SnapshotStorage } from "./storage";

const errorText = (e: unknown) => (typeof e === "string" ? e : e instanceof Error ? e.message : String(e));

/**
 * Download through the Rust command `download_snapshot_file` (the web layer cannot fetch GitHub release
 * assets: no CORS headers). The command only accepts https URLs under the configured data source.
 * Rust errors start with "server:" (HTTP error, URL refused, too large) or "network:".
 */
export async function tauriFetchBytes(url: string): Promise<Uint8Array> {
  try {
    const data = await invoke<ArrayBuffer>("download_snapshot_file", { url });
    return new Uint8Array(data);
  } catch (e) {
    const text = errorText(e);
    throw new FetchError(text, text.startsWith("server:") ? "server" : "network");
  }
}

/** The data source base URL compiled into the app ("" = none configured, loader disabled). */
export async function tauriSnapshotBaseUrl(): Promise<string> {
  try {
    return await invoke<string>("snapshot_base_url");
  } catch {
    return ""; // not running inside the Tauri app (plain browser, tests)
  }
}

/**
 * Cache in the app's own `snapshot` folder, through four Rust commands. Names are checked again in Rust.
 * Bytes travel as raw IPC bodies.
 */
export class TauriStorage implements SnapshotStorage {
  async read(name: string): Promise<Uint8Array | null> {
    try {
      return new Uint8Array(await invoke<ArrayBuffer>("snapshot_cache_read", { name }));
    } catch (e) {
      if (errorText(e) === "not_found") return null;
      throw e;
    }
  }
  async write(name: string, bytes: Uint8Array): Promise<void> {
    await invoke("snapshot_cache_write", bytes, { headers: { name } });
  }
  async remove(name: string): Promise<void> {
    await invoke("snapshot_cache_remove", { name });
  }
  async list(): Promise<string[]> {
    return invoke<string[]>("snapshot_cache_list");
  }
}
