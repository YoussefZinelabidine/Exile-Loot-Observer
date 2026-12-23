// A stash search that Rust applied for a hotkey (Ctrl+1..5) and could not: `elo://stash-apply-result` carries the
// result, and the overlay shows a short message at the cursor.

export interface StashApplyEvent {
  slot: number;
  result: { status: "ok" | "not_foreground" | "throttled" | "refused" | "error"; detail?: string };
}

/** The message for the player, or null when there is nothing to say (success, or a double press). */
export function stashFailureText(e: StashApplyEvent): string | null {
  const r = e.result;
  switch (r.status) {
    case "ok":
    case "throttled":
    case "not_foreground": // the player switched windows: nothing to say
      return null;
    default:
      return `Couldn't apply the search: ${r.detail ?? "something went wrong"}`;
  }
}
