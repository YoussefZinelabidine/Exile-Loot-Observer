import { invoke } from "@tauri-apps/api/core";
import { getVersion } from "@tauri-apps/api/app";
import { openUrl } from "@tauri-apps/plugin-opener";

/**
 * What the result panel can do besides showing text (job P4-F1). Everything goes through Rust or the official
 * opener plugin: the web layer never touches the clipboard or the disk, and never calls the trade site itself.
 */
export interface CheckActions {
  /** Opens a page in the player's default browser. */
  openUrl(url: string): Promise<void>;
  /** Appends one JSON line to the local "Verdict wrong" log. */
  logVerdictWrong(entry: Record<string, unknown>): Promise<void>;
  /** Puts text on the clipboard (done by Rust). */
  copyDebugInfo(text: string): Promise<void>;
  appVersion(): Promise<string>;
}

export const tauriActions: CheckActions = {
  openUrl: (url) => openUrl(url),
  logVerdictWrong: (entry) => invoke<void>("verdict_wrong_log", { entry }),
  copyDebugInfo: (text) => invoke<void>("copy_debug_info", { text }),
  appVersion: async () => {
    try {
      return await getVersion();
    } catch {
      return "unknown";
    }
  },
};
