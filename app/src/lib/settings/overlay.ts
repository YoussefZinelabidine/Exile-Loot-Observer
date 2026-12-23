import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import type { PanelPosition } from ".";

/** The part of the settings the overlay window uses. */
export interface OverlaySettings {
  panelPosition: PanelPosition;
  closeOnMouseLeave: boolean;
}

export const DEFAULT_OVERLAY_SETTINGS: OverlaySettings = { panelPosition: "cursor", closeOnMouseLeave: false };

/** Keeps `current` up to date: read at start, then every `elo://settings` event from Rust. */
export function watchOverlaySettings(onChange: (s: OverlaySettings) => void): () => void {
  let off: (() => void) | null = null;
  let cancelled = false;
  void invoke<OverlaySettings>("overlay_settings").then(onChange).catch(() => {});
  void listen<OverlaySettings>("elo://settings", (e) => onChange(e.payload))
    .then((un) => (cancelled ? un() : (off = un)))
    .catch(() => {});
  return () => {
    cancelled = true;
    off?.();
  };
}
