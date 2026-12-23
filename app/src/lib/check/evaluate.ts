import { parseItem, ParseError, type ParsedItem, type ParsedMod } from "../parser";
import { scoreItemDetailed, type BuildSummary, type ScoreDetails, type Verdict } from "../scoring";
import type { Freshness, LoadedSnapshot } from "../snapshot/loader";
import { buildTradeSearch, poedbUrl, wikiUrl, type TradeMod, type TradeSearch } from "../trade/query";

// What the Check an item screen shows for the pasted text. Pure: no DOM, no I/O.
// The main panel never names a build (design): build names appear in `why` only.

export type VerdictWord = "KEEP" | "PRICE CHECK" | "NO BUYER" | "NOT SCORED";

export interface ModRow {
  text: string;
  /** Highlighted: a mod the named build wants (passes the tier gate and is core for that build). */
  counted: boolean;
  /** Highlighted as the reason for the verdict: a fractured core mod that lifts NO BUYER. */
  reason: "fractured" | null;
  /** A free affix slot shown as a placeholder row ("Open suffix"), corrupted items only. */
  open: boolean;
  /** "T1" for rolled mods; null for implicits and crafts. */
  rollTier: string | null;
  demandTier: "S" | "A" | "B" | null;
  /** "implicit", "fractured", "crafted", "enchant" labels. */
  tag: string | null;
  /** Share of the named build's items that carry this stat (0-1), counted mods only. */
  share: number | null;
  /** Raw numbers from the snapshot for the "Why?" panel (counted mods only, else null). */
  demand: number | null;
  /** The cautious lower bound of `demand` that item scoring uses. */
  demandLow: number | null;
}

export interface Note {
  kind: "low_data" | "not_validated" | "corrupted" | "unrecognised";
  text: string;
}

export interface WhyBuild {
  id: string;
  label: string;
  fit: number;
  accounts: number;
  best: boolean;
}

export interface WhyView {
  title: string;
  /** Item name and best build, e.g. "Gale Coil · best fit: Life · Attack". */
  subtitle: string;
  /** Best build and its size, or null when no build is named. */
  buyer: { label: string; accounts: number } | null;
  fit: number | null;
  reasons: string[];
  coreMods: ModRow[];
  /** Mods on the item that the best build does not want. */
  notWanted: ModRow[];
  /** Best build first (when named), then the other builds the item partly fits, highest fit first. */
  builds: WhyBuild[];
  freshness: string;
}

export interface ResultView {
  item: ParsedItem;
  verdict: Verdict;
  word: VerdictWord;
  tone: "keep" | "check" | "none" | "neutral";
  /** One explanatory sentence under the verdict (never names a build). */
  headline: string;
  notes: Note[];
  mods: ModRow[];
  unrecognised: string[];
  /** Uniques: the price found, or null when the name is not in the price list. */
  price: { chaos: number | null } | null;
  why: WhyView;
  /** The pasted text, for "Copy debug info" and "Verdict wrong". */
  itemText: string;
  /** The snapshot this verdict came from (league, crawl date, patch). */
  snapshot: Freshness;
  /** "Open trade search": the URL to open in the player's browser. */
  trade: TradeSearch;
  /** Wiki and poedb pages of the base (of the unique's name for uniques). */
  links: { label: string; url: string }[];
}

export type ErrorCode = "unidentified" | "unsupported_language" | "not_an_item";

export type CheckState =
  | { kind: "empty" }
  | { kind: "no_data" }
  | { kind: "unsupported"; title: string }
  | { kind: "error"; code: ErrorCode; message: string }
  | { kind: "result"; view: ResultView };

export const UNSUPPORTED_TEXT = "ELO can't score this kind of item yet.";

const ERROR_TEXT: Record<ErrorCode, string> = {
  unidentified: "Identify this item first: its mods are hidden until it is identified.",
  unsupported_language: "ELO currently supports the English client only. Switch the game language to English and copy the item again.",
  not_an_item: "That doesn't look like a Path of Exile item. In game, point at an item, press Ctrl+C and paste it here.",
};

const WORD: Record<Verdict["result"], VerdictWord> = {
  KEEP: "KEEP",
  PRICE_CHECK: "PRICE CHECK",
  NO_BUYER: "NO BUYER",
  NOT_SCORED: "NOT SCORED",
};

export function evaluateItem(text: string, snapshot: LoadedSnapshot | null): CheckState {
  if (!text.trim()) return { kind: "empty" };
  if (!snapshot) return { kind: "no_data" };

  let parsed;
  try {
    parsed = parseItem(text, snapshot.patch);
  } catch (e) {
    const code = e instanceof ParseError ? e.code : "not_an_item";
    if (code === "unsupported_item") return { kind: "unsupported", title: unsupportedTitle(text) };
    const known: ErrorCode =
      code === "unidentified" || code === "unsupported_language" ? code : "not_an_item";
    return { kind: "error", code: known, message: ERROR_TEXT[known] };
  }
  const details = scoreItemDetailed(parsed, snapshot.patch, snapshot.daily);
  if (details.verdict.reasons.includes("unsupported_item")) return { kind: "unsupported", title: unsupportedTitle(text) };
  return { kind: "result", view: buildView(parsed, details, snapshot, text) };
}

/** Heading of the NOT SCORED panel: the pasted item's name, else its Item Class text, else "Item". */
function unsupportedTitle(text: string): string {
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l !== "" && !/^-{3,}$/.test(l));
  const rarityAt = lines.findIndex((l) => l.startsWith("Rarity:"));
  const name = rarityAt >= 0 ? lines[rarityAt + 1] : undefined;
  if (name && !name.startsWith("Item Class:")) return name;
  const cls = lines.find((l) => l.startsWith("Item Class:"));
  return cls ? cls.slice("Item Class:".length).trim() || "Item" : "Item";
}

function openSlotRows(item: ParsedItem): ModRow[] {
  const rows: ModRow[] = [];
  const add = (n: number, label: string) => {
    for (let i = 0; i < n; i++) {
      rows.push({ text: label, counted: false, reason: null, open: true, rollTier: null, demandTier: null, tag: null, share: null, demand: null, demandLow: null });
    }
  };
  add(item.open_prefixes ?? 0, "Open prefix");
  add(item.open_suffixes ?? 0, "Open suffix");
  return rows;
}

function corruptedNote(item: ParsedItem): string {
  const p = item.open_prefixes ?? 0;
  const s = item.open_suffixes ?? 0;
  const part = (n: number, one: string, many: string) => (n === 0 ? null : n === 1 ? `the open ${one}` : `the ${n} open ${many}`);
  const parts = [part(p, "prefix", "prefixes"), part(s, "suffix", "suffixes")].filter((x): x is string => x !== null);
  const total = p + s;
  if (total === 0) return "Corrupted: open slots can't be crafted, so they don't count";
  return `Corrupted: ${parts.join(" and ")} can't be crafted, so ${total === 1 ? "it doesn't" : "they don't"} count`;
}

function buildView(
  parsed: { item: ParsedItem; mods: ParsedMod[]; mod_lines: string[]; unrecognised: string[] },
  details: ScoreDetails,
  snapshot: LoadedSnapshot,
  itemText: string,
): ResultView {
  const { item } = parsed;
  const { verdict, builds } = details;
  const best = builds.find((b) => b.id === verdict.best_buyer) ?? null;
  const word = WORD[verdict.result];
  const reasons = new Set(verdict.reasons);

  const nodeMods = verdict.best_buyer ? snapshot.daily.demand[item.item_class]?.[verdict.best_buyer]?.mods ?? [] : [];
  const mods: ModRow[] = parsed.mods.map((m, i) => {
    // Counted = passes the tier gate AND is a core stat of the named build (not merely the same stat).
    const counted = details.mod_qualifies[i] && m.stat_ids.some((id) => verdict.counted_stat_ids.includes(id));
    const demand = counted ? nodeMods.find((d) => m.stat_ids.includes(d.stat_id)) : undefined;
    return {
      text: parsed.mod_lines[i],
      counted,
      reason: details.boost_mod_indexes.includes(i) ? "fractured" : null,
      open: false,
      rollTier: m.tier === null ? null : `T${m.tier}`,
      demandTier: demand?.demand_tier ?? null,
      tag: m.source === "explicit" ? null : m.source === "corruption_implicit" ? "corruption" : m.source,
      share: demand ? demand.share : null,
      demand: demand ? demand.demand : null,
      demandLow: demand ? demand.demand_low : null,
    };
  });
  const rows = item.corrupted ? [...mods, ...openSlotRows(item)] : mods;

  const notes: Note[] = [];
  if (verdict.low_data && best) {
    notes.push({
      kind: "low_data",
      text: `Low data (n=${best.accounts})${reasons.has("cap_low_data") ? " · verdict capped" : ""}`,
    });
  }
  if (reasons.has("cap_not_validated")) {
    notes.push({
      kind: "not_validated",
      // validated data that still caps the verdict: this item class has no validated thresholds yet
      text: `${snapshot.daily.validated ? "Not validated for this item class yet" : "The data hasn't been validated yet"}${reasons.has("keep_fit") ? " · verdict capped" : ""}`,
    });
  }
  if (reasons.has("corrupted_open_slots_ignored")) notes.push({ kind: "corrupted", text: corruptedNote(item) });
  if (reasons.has("unrecognised_mods")) {
    notes.push({
      kind: "unrecognised",
      text: "Some mod lines weren't recognised. The verdict uses the lines ELO knows.",
    });
  }

  const price = reasons.has("unique_price_lookup") ? { chaos: verdict.special_price_chaos ?? null } : null;

  const whyBuilds: WhyView["builds"] = [
    ...(best ? [{ id: best.id, label: best.label, fit: best.fit, accounts: best.accounts, best: true }] : []),
    ...builds
      .filter((b) => b.id !== verdict.best_buyer && b.fit > 0)
      .sort((a, b) => b.fit - a.fit)
      .slice(0, 3)
      .map((b) => ({ id: b.id, label: b.label, fit: b.fit, accounts: b.accounts, best: false })),
  ];
  const itemName = item.name ?? item.base;

  const tradeMods: TradeMod[] = parsed.mods.flatMap((m, i) => {
    const row = mods[i];
    if (!row.counted || (m.source !== "explicit" && m.source !== "fractured")) return [];
    // Only the stats of this mod that the build wants.
    const wanted = m.stat_ids.filter((id) => verdict.counted_stat_ids.includes(id));
    const whole = wanted.length === m.stat_ids.length;
    return [
      {
        source: m.source,
        stat_ids: whole ? m.stat_ids : wanted,
        values: whole ? m.values : [],
        text: parsed.mod_lines[i],
      },
    ];
  });
  const trade = buildTradeSearch(
    { item, mods: tradeMods, pinBase: reasons.has("boost_base_value") },
    snapshot.patch,
    snapshot.freshness.league,
  );
  const pageName = item.rarity === "Unique" && item.name ? item.name : item.base;
  const links = [
    { label: "Wiki", url: wikiUrl(pageName) },
    { label: "poedb", url: poedbUrl(pageName) },
  ];

  return {
    item,
    verdict,
    word,
    tone:
      verdict.result === "KEEP" ? "keep" : verdict.result === "PRICE_CHECK" ? "check" : verdict.result === "NO_BUYER" ? "none" : "neutral",
    headline: headlineFor(verdict),
    notes,
    mods: rows,
    unrecognised: parsed.unrecognised,
    price,
    why: {
      title: `Why ${word}`,
      subtitle: best ? `${itemName} · best fit: ${best.label}` : itemName,
      buyer: best ? { label: best.label, accounts: best.accounts } : null,
      fit: verdict.fit,
      reasons: reasonLines(reasons, best),
      coreMods: mods.filter((m) => m.counted),
      notWanted: best ? mods.filter((m) => !m.counted && m.tag !== "implicit") : [],
      builds: whyBuilds,
      freshness: freshnessLine(snapshot.freshness),
    },
    itemText,
    snapshot: snapshot.freshness,
    trade,
    links,
  };
}

/** The sentence under the verdict. It never names a build: that belongs to the "Why?" section. */
function headlineFor(verdict: Verdict): string {
  const r = new Set(verdict.reasons);
  if (r.has("unique_price_lookup")) return "Unique item: ELO doesn't score uniques.";
  if (r.has("unsupported_item")) return UNSUPPORTED_TEXT;
  switch (verdict.result) {
    case "KEEP":
      return "Worth keeping: its mods are ones builds want, at good tiers.";
    case "NO_BUYER":
      return "No ladder buyer found: no popular build wants this combination.";
    case "PRICE_CHECK":
      if (r.has("keep_fit") && r.has("cap_low_data")) return "Would be a KEEP, but the data for this build is thin.";
      if (r.has("keep_fit")) return "Would be a KEEP, but the data isn't validated yet.";
      if (r.has("niche_build_fit")) return "Fits a small build. Check the price before selling.";
      if (r.has("partial_fit")) return "Part of this item is wanted by builds. Check the price before selling.";
      if (r.has("boost_fractured_core_mod")) return "It has a fractured mod builds want. Check the price before selling.";
      if (r.has("boost_base_value")) return "The base itself is worth money. Check the price before selling.";
      if (r.has("boost_crafting_potential")) return "Good mods and room to craft on. Check the price before selling.";
      return "Not enough data to rule out a buyer. Check the price before selling.";
    default:
      return "";
  }
}

function reasonLines(reasons: Set<string>, best: BuildSummary | null): string[] {
  const out: string[] = [];
  const who = best?.label ?? "a build";
  const text: Record<string, string> = {
    keep_fit: `Several of its mods are ones ${who} wants, at good tiers.`,
    partial_fit: `Some of its mods are ones ${who} wants.`,
    niche_build_fit: `It fits ${who}, which has few players.`,
    no_fit: "None of its mods is a good enough roll for a build that wants it.",
    boost_base_value: "The base type sells for a good price.",
    boost_crafting_potential: "It has useful mods and an open affix to craft on.",
    boost_fractured_core_mod: "A fractured mod is one builds want.",
    cap_low_data: "The data for this build is thin, so the verdict is capped.",
    cap_not_validated: "The data isn't validated yet, so the verdict is capped.",
    corrupted_open_slots_ignored: "Corrupted: open slots can't be crafted.",
    unrecognised_mods: "Some lines weren't recognised and were left out.",
  };
  for (const [k, t] of Object.entries(text)) if (reasons.has(k)) out.push(t);
  return out;
}

export function freshnessLine(f: Freshness): string {
  const age = f.age_days === 0 ? "today" : f.age_days === 1 ? "1 day ago" : `${f.age_days} days ago`;
  const chars = typeof f.characters_used === "number" ? ` · ${f.characters_used.toLocaleString("en-US")} characters` : "";
  return `${f.league} · ladder data from ${age} (${f.crawl_date})${chars} · game patch ${f.game_patch}${f.source === "cache" ? " · saved copy" : ""}`;
}

/** The text "Copy debug info" puts on the clipboard (last item text, app version, snapshot date, verdict). */
export function debugInfoText(view: ResultView, appVersion: string): string {
  const f = view.snapshot;
  return [
    `App version: ${appVersion}`,
    `Snapshot: ${f.league}, ladder data ${f.crawl_date}, game patch ${f.game_patch}, published ${f.published_at}`,
    `Verdict: ${view.word} (best build: ${view.verdict.best_buyer ?? "none"}, fit ${view.verdict.fit ?? "n/a"}, reasons: ${view.verdict.reasons.join(", ") || "none"})`,
    "",
    "Item text:",
    view.itemText.trim(),
  ].join("\n");
}

/** One entry of the local "Verdict wrong" log (a JSON object; Rust adds the time). */
export function verdictWrongEntry(view: ResultView, appVersion: string): Record<string, unknown> {
  const f = view.snapshot;
  return {
    app_version: appVersion,
    item_text: view.itemText,
    verdict: view.verdict.result,
    best_buyer: view.verdict.best_buyer,
    fit: view.verdict.fit,
    reasons: view.verdict.reasons,
    counted_stat_ids: view.verdict.counted_stat_ids,
    snapshot: { league: f.league, crawl_date: f.crawl_date, game_patch: f.game_patch, published_at: f.published_at },
  };
}
