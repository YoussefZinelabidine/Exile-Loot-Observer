import { invoke } from "@tauri-apps/api/core";
import { writable, get } from "svelte/store";

// ELO's settings (job P4-F4). Rust owns them (settings.json via tauri-plugin-store, hotkey registration, validation);
// this module is the web layer's copy plus the same validation rules, so the key-capture field can refuse a key
// before asking Rust. Rust checks again.

export interface Binding {
  ctrl: boolean;
  alt: boolean;
  shift: boolean;
  /** `A`..`Z`, `0`..`9` or `F1`..`F12`. */
  key: string;
}

export type PanelPosition = "cursor" | "corner";

export interface Settings {
  quick: Binding;
  panel: Binding;
  restoreClipboard: boolean;
  panelPosition: PanelPosition;
  closeOnMouseLeave: boolean;
  firstRunDone: boolean;
}

export const DEFAULT_SETTINGS: Settings = {
  quick: { ctrl: true, alt: false, shift: false, key: "D" },
  panel: { ctrl: true, alt: false, shift: true, key: "D" },
  restoreClipboard: true,
  panelPosition: "cursor",
  closeOnMouseLeave: false,
  firstRunDone: false,
};

export const bindingLabel = (b: Binding): string =>
  [b.ctrl && "Ctrl", b.alt && "Alt", b.shift && "Shift", b.key].filter(Boolean).join("+");

export const sameBinding = (a: Binding, b: Binding): boolean =>
  a.ctrl === b.ctrl && a.alt === b.alt && a.shift === b.shift && a.key === b.key;

const KEY_RE = /^([A-Z0-9]|F([1-9]|1[0-2]))$/;

/** Ctrl+1 .. Ctrl+5 with no other modifier: the stash search hotkeys. */
export const isSearchHotkey = (b: Binding): boolean => b.ctrl && !b.alt && !b.shift && /^[1-5]$/.test(b.key);

/** The rules for one hotkey (the same as `Binding::validate` in src-tauri/src/settings.rs). null = fine. */
export function validateBinding(b: Binding): string | null {
  if (!KEY_RE.test(b.key)) return "Use a letter, a digit or F1 to F12 as the main key.";
  if (!b.ctrl && !b.alt) return "Add Ctrl or Alt: a hotkey without one would fire while you type or play.";
  if (b.ctrl && !b.alt && !b.shift && ["A", "C", "V", "F"].includes(b.key)) {
    return `${bindingLabel(b)} is taken: ELO uses Ctrl+C, Ctrl+A, Ctrl+V and Ctrl+F itself. Pick another key.`;
  }
  if (b.alt && !b.ctrl && !b.shift && b.key === "F4") return "Alt+F4 closes windows. Pick another key.";
  return null;
}

/** The rules for the two hotkeys together; `searchHotkeys`: Ctrl+1..5 are turned on. */
export function validateHotkeys(quick: Binding, panel: Binding, searchHotkeys: boolean): string | null {
  const q = validateBinding(quick);
  if (q) return `Quick check: ${q}`;
  const p = validateBinding(panel);
  if (p) return `Panel: ${p}`;
  if (sameBinding(quick, panel)) return `Quick check and Panel can't both be ${bindingLabel(quick)}.`;
  if (searchHotkeys) {
    for (const [name, b] of [["Quick check", quick], ["Panel", panel]] as const) {
      if (isSearchHotkey(b)) {
        return `${name} can't be ${bindingLabel(b)}: Ctrl+1 to Ctrl+5 apply your saved stash searches. Turn those off first or pick another key.`;
      }
    }
  }
  return null;
}

export type Capture =
  /** Only modifier keys so far: keep waiting. */
  | { kind: "waiting" }
  /** Esc: cancel the capture (Esc itself can't be a hotkey). */
  | { kind: "cancel" }
  | { kind: "binding"; binding: Binding }
  | { kind: "refused"; reason: string };

export interface KeyLike {
  code: string;
  ctrlKey: boolean;
  altKey: boolean;
  shiftKey: boolean;
  metaKey?: boolean;
}

/** What a key press in the capture field means. Uses `code`, so the layout and Shift don't change the key. */
export function captureKey(e: KeyLike): Capture {
  if (/^(Control|Alt|Shift|Meta|OS)(Left|Right)$/.test(e.code)) return { kind: "waiting" };
  if (e.code === "Escape") return { kind: "cancel" };
  if (e.metaKey) return { kind: "refused", reason: "The Windows key can't be part of a hotkey." };
  const m = /^Key([A-Z])$/.exec(e.code) ?? /^Digit([0-9])$/.exec(e.code) ?? /^(F(?:[1-9]|1[0-2]))$/.exec(e.code);
  if (!m) return { kind: "refused", reason: "Use a letter, a digit or F1 to F12 as the main key." };
  const binding: Binding = { ctrl: e.ctrlKey, alt: e.altKey, shift: e.shiftKey, key: m[1] };
  const reason = validateBinding(binding);
  return reason ? { kind: "refused", reason } : { kind: "binding", binding };
}

// --- the store ----------------------------------------------------------------------------------------------------

export interface SettingsBackend {
  get(): Promise<Settings>;
  /** Rust validates, saves, applies and returns the settings now in force; it rejects with a message. */
  set(s: Settings): Promise<Settings>;
}

export const tauriSettingsBackend: SettingsBackend = {
  get: () => invoke<Settings>("settings_get"),
  set: (settings) => invoke<Settings>("settings_set", { settings }),
};

/** The settings in force. `loaded` is false until Rust answered (or failed to). */
export const settingsStore = writable<Settings>(structuredClone(DEFAULT_SETTINGS));
export const settingsLoaded = writable(false);

/** Fills in what a partial or older object lacks. */
export function withDefaults(raw: Partial<Settings> | null | undefined): Settings {
  const r = raw ?? {};
  return {
    ...DEFAULT_SETTINGS,
    ...r,
    quick: { ...DEFAULT_SETTINGS.quick, ...(r.quick ?? {}) },
    panel: { ...DEFAULT_SETTINGS.panel, ...(r.panel ?? {}) },
  };
}

export async function loadSettings(backend: SettingsBackend = tauriSettingsBackend): Promise<void> {
  try {
    settingsStore.set(withDefaults(await backend.get()));
  } catch (e) {
    // Not inside the Tauri app (or Rust is not ready): the defaults stay. The first-run screen is not shown then.
    console.error("could not read the settings", e);
    settingsStore.update((s) => ({ ...s, firstRunDone: true }));
  }
  settingsLoaded.set(true);
}

export type SaveResult = { ok: true } | { ok: false; error: string };

/**
 * Changes some settings. The hotkeys are checked here first (so the message comes without a round trip), then Rust
 * validates, saves and applies them. On a failure the settings in force stay as they were.
 */
export async function updateSettings(
  patch: Partial<Settings>,
  opts: { searchHotkeys?: boolean; backend?: SettingsBackend } = {},
): Promise<SaveResult> {
  const next = withDefaults({ ...get(settingsStore), ...patch });
  const problem = validateHotkeys(next.quick, next.panel, opts.searchHotkeys ?? false);
  if (problem) return { ok: false, error: problem };
  try {
    settingsStore.set(withDefaults(await (opts.backend ?? tauriSettingsBackend).set(next)));
    return { ok: true };
  } catch (e) {
    return { ok: false, error: typeof e === "string" ? e : "Couldn't save the settings." };
  }
}
