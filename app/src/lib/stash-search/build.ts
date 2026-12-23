import handlerTable from "../../../../shared/stat-handlers.json";
import type { DailyFile, PatchFile } from "../snapshot/types";
import { atLeastPattern } from "./numbers";

// The stash search builder (job P4-F3). Pure: no DOM, no I/O. Inputs are the patch file (search fragments, tier
// ladders) and the daily file (a build's core mods); the output is the string the player pastes into the game's
// stash search box (250 characters at most).

export const MAX_SEARCH_LENGTH = 250;
export const AMBER_FROM = 230;

export type MinRoll = "gate" | "any" | "top2" | "best";
export type MatchMode = "any" | "all" | "atleast2";

export const MIN_ROLL_LABEL: Record<MinRoll, string> = {
  gate: "Same as the verdict",
  any: "Any roll",
  top2: "Top 2 tiers",
  best: "Best tier only",
};
export const MODE_LABEL: Record<MatchMode, string> = {
  any: "Any of these",
  all: "All of these",
  atleast2: "At least 2 of these",
};

type Fragment = PatchFile["search_fragments"][string][number];

export interface ModChoice {
  /** Stable id of the fragment: its stat ids and text (poe.re's own ids can change on regeneration). */
  key: string;
  fragment: Fragment;
  text: string;
  /** The stat the build demand is looked up by. */
  statId: string;
  /** A core mod of the chosen build (else it is only listed under "Show all mods"). */
  core: boolean;
  demandTier: "S" | "A" | "B" | null;
  share: number | null;
}

export interface Selection {
  key: string;
  minRoll: MinRoll;
}

export interface SearchSettings {
  itemClass: string;
  buildId: string;
  selections: Selection[];
  mode: MatchMode;
  showAll: boolean;
}

export const fragmentKey = (f: Fragment): string => `${f.stat_ids.join(",")}|${f.text}`;

/** Item classes that have search fragments, with their display names. */
export function itemTypes(patch: PatchFile): { id: string; label: string }[] {
  return Object.keys(patch.search_fragments)
    .filter((id) => patch.item_classes[id]?.scored !== false && patch.search_fragments[id].length > 0)
    .map((id) => ({ id, label: patch.item_classes[id]?.label ?? id }));
}

/** Build nodes that have demand data for the item class and can be chosen. */
export function buildsFor(daily: DailyFile, itemClass: string): { id: string; label: string; accounts: number }[] {
  const demand = daily.demand[itemClass] ?? {};
  return daily.build_nodes
    .filter((n) => demand[n.id] && n.shown_on_own)
    .map((n) => ({ id: n.id, label: n.label, accounts: n.accounts }));
}

const TIER_RANK = { S: 0, A: 1, B: 2 } as const;

/**
 * The mods the player can tick: the build's core mods (those that have a search fragment) sorted by demand tier, then
 * demand; with `showAll`, every other fragment of the item class follows. `unmatched` counts core mods without a
 * fragment (they cannot be searched).
 */
export function listChoices(
  patch: PatchFile,
  daily: DailyFile,
  itemClass: string,
  buildId: string,
  showAll: boolean,
): { choices: ModChoice[]; unmatched: number } {
  const fragments = patch.search_fragments[itemClass] ?? [];
  const mods = (daily.demand[itemClass]?.[buildId]?.mods ?? []).filter((m) => m.core);
  const ordered = [...mods].sort(
    (a, b) =>
      (a.demand_tier ? TIER_RANK[a.demand_tier] : 3) - (b.demand_tier ? TIER_RANK[b.demand_tier] : 3) || b.demand - a.demand,
  );
  const used = new Set<string>();
  const choices: ModChoice[] = [];
  let unmatched = 0;
  for (const m of ordered) {
    const f =
      fragments.find((x) => x.stat_ids.length === 1 && x.stat_ids[0] === m.stat_id && !used.has(fragmentKey(x))) ??
      fragments.find((x) => x.stat_ids.includes(m.stat_id) && !used.has(fragmentKey(x)));
    if (!f) {
      unmatched++;
      continue;
    }
    used.add(fragmentKey(f));
    choices.push({
      key: fragmentKey(f),
      fragment: f,
      text: f.text,
      statId: m.stat_id,
      core: true,
      demandTier: m.demand_tier,
      share: m.share,
    });
  }
  if (showAll) {
    for (const f of fragments) {
      if (used.has(fragmentKey(f))) continue;
      choices.push({ key: fragmentKey(f), fragment: f, text: f.text, statId: f.stat_ids[0], core: false, demandTier: null, share: null });
    }
  }
  return { choices, unmatched };
}

/** The first `n` core mods are ticked, at the verdict's own tier gate. */
export function defaultSelections(choices: ModChoice[], n = 3): Selection[] {
  return choices
    .filter((c) => c.core)
    .slice(0, n)
    .map((c) => ({ key: c.key, minRoll: "gate" as const }));
}

// --- minimum roll ---------------------------------------------------------------------------------------------

const INVERSE = handlerTable.inverse as Record<string, { op: string; by?: number }>;

/**
 * Factor from the number shown in the item text to the raw stat value (see parser/translations.ts), for a stat whose
 * text has exactly one number. Null when the text has several stats, an unknown handler, or no translation.
 */
function displayToRaw(patch: PatchFile, statId: string): number | null {
  const t = patch.translations.find((x) => x.ids.length === 1 && x.ids[0] === statId);
  const handlers = t?.english[0]?.index_handlers?.[0] ?? [];
  let f = 1;
  for (const h of handlers) {
    // Only handlers that show whole numbers: a one-decimal or converted display cannot take a digit-based limit.
    if (!(h === "canonical_stat" || h === "negate" || h.endsWith("_0dp"))) return null;
    const e = INVERSE[h];
    if (!e) return null;
    if (e.op === "multiply" && typeof e.by === "number") f *= e.by;
    else if (e.op !== "identity") return null;
  }
  return f > 0 ? f : null;
}

/**
 * The lowest roll to search for, in the number shown on the item, or null for "any roll" (or when it cannot be
 * worked out: no tier ladder, a hybrid stat, a display conversion that is not a plain factor).
 * Across the tier ladders of the item class's bases the loosest value is used, so no wanted item is missed.
 */
export function minimumRoll(
  patch: PatchFile,
  daily: DailyFile,
  itemClass: string,
  statId: string,
  setting: MinRoll,
): number | null {
  if (setting === "any") return null;
  const factor = displayToRaw(patch, statId);
  if (factor === null || factor < 0) return null;
  const setKeys = new Set(
    Object.values(patch.bases)
      .filter((b) => b.item_class === itemClass)
      .map((b) => b.tier_set),
  );
  const { top_fraction, always_top_tiers } = daily.params.tier_gate;
  let best: number | null = null;
  for (const key of setKeys) {
    const families = Object.values(patch.tier_sets[key] ?? {}).filter((f) => f.stat_ids.length === 1 && f.stat_ids[0] === statId);
    for (const fam of families) {
      const ladder = fam.tiers.length;
      const limit =
        setting === "best" ? 1 : setting === "top2" ? Math.min(2, ladder) : Math.max(always_top_tiers, Math.ceil(top_fraction * ladder - 1e-9));
      const tier = fam.tiers[Math.min(limit, ladder) - 1];
      const raw = tier?.stats.find((s) => s.id === statId)?.min;
      if (typeof raw !== "number" || raw <= 0) continue;
      // Rounded down: a looser search never hides a wanted item.
      const shown = Math.floor(raw / factor + 1e-9);
      if (shown > 0 && (best === null || shown < best)) best = shown;
    }
  }
  return best;
}

// --- one term -------------------------------------------------------------------------------------------------

const NUMBER_TOKEN = /\\d\+|\[\\d\.\]\+/g;

export interface Term {
  key: string;
  regex: string;
  /** The roll limit is part of the regex. */
  rolled: boolean;
  /** Why a wanted roll limit is not in the regex (no number placement, or no ladder). */
  note: string | null;
}

/** The regex of one mod: the fragment, with an "at least `min`" pattern where its number placement allows. */
export function termFor(fragment: Fragment, min: number | null): Term {
  const key = fragmentKey(fragment);
  const base = fragment.regex;
  if (min === null) return { key, regex: base, rolled: false, note: null };
  const pat = atLeastPattern(min);
  const p = fragment.number;
  if (p?.on && p.on.length > 0) {
    // The fragment has its own digit run (`\d+`); the first one is the mod's value.
    let seen = false;
    const swapped = base.replace(NUMBER_TOKEN, (tok) => (seen ? tok : ((seen = true), `(${pat})`)));
    if (seen) return { key, regex: swapped, rolled: true, note: null };
  }
  if (p?.before && p.before.length > 0 && !base.startsWith("^")) {
    return { key, regex: `(${pat})[^\\d]*${base}`, rolled: true, note: null };
  }
  if (p?.after && p.after.length > 0) {
    return { key, regex: `${base.replace(/\$$/, "")}[^\\d]*(${pat})`, rolled: true, note: null };
  }
  return { key, regex: base, rolled: false, note: "no roll limit possible for this mod" };
}

// --- the whole string -------------------------------------------------------------------------------------------

/** A quoted search term. The game drops a leading space inside quotes, so one is written as \s. */
export function quote(inner: string): string {
  return `"${inner.startsWith(" ") ? "\\s" + inner.slice(1) : inner}"`;
}

/**
 * "At least 2 of these" without lookaheads: n quoted terms the game ANDs, term i matching any of the OTHER regexes.
 * An item with fewer than two of the mods cannot satisfy all n terms (one mod leaves its own term unmatched).
 */
export function atLeastTwo(regexes: string[]): string[] {
  return regexes.map((_, i) => regexes.filter((_, j) => j !== i).join("|"));
}

/** The string for these regexes in a match mode (empty for none). */
export function combine(regexes: string[], mode: MatchMode): string {
  if (regexes.length === 0) return "";
  if (regexes.length === 1) return quote(regexes[0]);
  switch (mode) {
    case "any":
      return quote(regexes.join("|"));
    case "all":
      // the game ANDs space-separated terms
      return regexes.map(quote).join(" ");
    case "atleast2":
      return atLeastTwo(regexes).map(quote).join(" ");
  }
}

export type LengthStatus = "empty" | "ok" | "amber" | "over";
export function lengthStatus(n: number): LengthStatus {
  return n === 0 ? "empty" : n > MAX_SEARCH_LENGTH ? "over" : n >= AMBER_FROM ? "amber" : "ok";
}

export interface BuiltSearch {
  search: string;
  length: number;
  status: LengthStatus;
  terms: Term[];
  /** Ticked mods that no longer exist in the current fragments (dropped). */
  dropped: string[];
}

export function buildSearch(patch: PatchFile, daily: DailyFile, s: SearchSettings): BuiltSearch {
  const { choices } = listChoices(patch, daily, s.itemClass, s.buildId, true);
  const byKey = new Map(choices.map((c) => [c.key, c]));
  const terms: Term[] = [];
  const dropped: string[] = [];
  for (const sel of s.selections) {
    const c = byKey.get(sel.key);
    if (!c) {
      dropped.push(sel.key);
      continue;
    }
    const single = c.fragment.stat_ids.length === 1 && (c.fragment.text.match(/#/g) ?? []).length === 1;
    const min = single ? minimumRoll(patch, daily, s.itemClass, c.statId, sel.minRoll) : null;
    const t = termFor(c.fragment, min);
    if (!single && sel.minRoll !== "any") t.note = "no roll limit for a hybrid mod";
    else if (min === null && sel.minRoll !== "any" && c.fragment.number) t.note = "no tier ladder to take a roll limit from";
    terms.push(t);
  }
  const search = combine(
    terms.map((t) => t.regex),
    s.mode,
  );
  return { search, length: search.length, status: lengthStatus(search.length), terms, dropped };
}

/** First fix for a string that is too long: no roll limits. */
export function loosen(s: SearchSettings): SearchSettings {
  return { ...s, selections: s.selections.map((x) => ({ ...x, minRoll: "any" })) };
}

/**
 * Second fix: two searches with the ticked mods shared out so both are as short as possible. Each keeps the match
 * mode (a half with a single mod is just that mod). Null when a half is still too long.
 */
export function splitSearch(patch: PatchFile, daily: DailyFile, s: SearchSettings): [BuiltSearch, BuiltSearch] | null {
  if (s.selections.length < 2) return null;
  const whole = buildSearch(patch, daily, s);
  const lengthOf = (key: string) => whole.terms.find((t) => t.key === key)?.regex.length ?? 0;
  const sorted = [...s.selections].sort((a, b) => lengthOf(b.key) - lengthOf(a.key));
  const halves: [Selection[], Selection[]] = [[], []];
  const sums = [0, 0];
  for (const sel of sorted) {
    const i = sums[0] <= sums[1] ? 0 : 1;
    halves[i].push(sel);
    sums[i] += lengthOf(sel.key) + 3;
  }
  // keep the player's order inside each half
  const order = new Map(s.selections.map((x, i) => [x.key, i]));
  const built = halves.map((h) =>
    buildSearch(patch, daily, { ...s, selections: h.sort((a, b) => order.get(a.key)! - order.get(b.key)!) }),
  ) as [BuiltSearch, BuiltSearch];
  return built.every((b) => b.length > 0 && b.length <= MAX_SEARCH_LENGTH) ? built : null;
}
