// "What to farm" ranking. Pure functions over the loaded snapshot, no I/O.
// Ranking = market demand (Σ per-build demand × accounts, see scoring/market.ts). Demand already is the lift
// of the build's wear rate over the natural roll rate, so lift is used for ranking and never shown.
import { compareIds } from "../scoring/compare";
import { marketDemand } from "../scoring";
import type { DailyBuildNode, DailyFile, PatchFile } from "../snapshot/types";

export type FarmTier = "S" | "A" | "B" | null;

export interface ClassOption {
  id: string;
  label: string;
  scored: boolean;
}

export interface BuildOption {
  /** "" = all builds. */
  id: string;
  label: string;
  level: "all" | "archetype" | "main_skill";
  low_data: boolean;
}

export interface FarmRow {
  rank: number;
  stat_id: string;
  text: string;
  tier: FarmTier;
  /** 0..1: accounts-weighted share of the builds in view that wear the mod. */
  share: number;
  top_build: string;
  top_build_id: string;
}

export type FarmEmpty = "no_snapshot" | "not_scored" | "no_data";

export interface FarmView {
  rows: FarmRow[];
  empty: FarmEmpty | null;
  /** Effective accounts behind the numbers (the chosen node, or all builds). */
  sample_size: number | null;
  crawl_date: string | null;
  low_data: boolean;
}

const TIER_ORDER: Record<string, number> = { S: 3, A: 2, B: 1 };

/** Item classes known to the patch file, scored ones first, then by label. */
export function classOptions(patch: PatchFile | null | undefined): ClassOption[] {
  if (!patch) return [];
  return Object.entries(patch.item_classes)
    .map(([id, c]) => ({ id, label: c.label ?? id, scored: c.scored }))
    .sort((a, b) => Number(b.scored) - Number(a.scored) || compareIds(a.label, b.label) || compareIds(a.id, b.id));
}

const DEFAULT_ORDER = ["Ring", "Amulet", "Belt", "Helmet", "Body Armour", "Gloves", "Boots"];

/** Default item type: first scored class of a fixed order, else the first scored class, else the first class. */
export function defaultClass(options: ClassOption[]): string {
  for (const id of DEFAULT_ORDER) if (options.some((o) => o.id === id && o.scored)) return id;
  return (options.find((o) => o.scored) ?? options[0])?.id ?? "";
}

/** Bases of an item class, by name. */
export function baseOptions(patch: PatchFile | null | undefined, itemClass: string): string[] {
  if (!patch) return [];
  return Object.entries(patch.bases)
    .filter(([, b]) => b.item_class === itemClass)
    .map(([name]) => name)
    .sort(compareIds);
}

/**
 * Build filter choices: "All builds", then archetypes, then main skills. Only nodes that can be shown on their own are offered;
 * those with the low-data marker keep a "(low data)" label.
 */
export function buildOptions(daily: DailyFile | null | undefined): BuildOption[] {
  const all: BuildOption = { id: "", label: "All builds", level: "all", low_data: false };
  if (!daily) return [all];
  const pick = (level: "archetype" | "main_skill") =>
    daily.build_nodes
      .filter((n) => n.level === level && n.shown_on_own)
      .sort((a, b) => b.accounts - a.accounts || compareIds(a.id, b.id))
      .map((n) => ({ id: n.id, label: n.label, level, low_data: n.low_data }));
  return [all, ...pick("archetype"), ...pick("main_skill")];
}

type Translation = PatchFile["translations"][number];
const translationCache = new WeakMap<PatchFile, Map<string, Translation>>();

function translationOf(patch: PatchFile, statId: string): Translation | undefined {
  let m = translationCache.get(patch);
  if (!m) {
    m = new Map();
    for (const t of patch.translations) for (const id of t.ids) if (!m.has(id) || t.ids.length === 1) m.set(id, t);
    translationCache.set(patch, m);
  }
  return m.get(statId);
}

/** Display text and a de-duplication key (paired stats such as min/max damage share one translation). */
export function statLabel(patch: PatchFile, statId: string): { text: string; key: string } {
  const t = translationOf(patch, statId);
  if (!t) return { text: statId, key: statId };
  const idx = Math.max(0, t.ids.indexOf(statId));
  const usable = t.english.filter((e) => e.format?.[idx] !== "ignore");
  const e = usable.find((x) => (x.condition?.[idx]?.min ?? 0) >= 1) ?? usable[0] ?? t.english[0];
  if (!e?.string) return { text: statId, key: statId };
  const text = e.string.replace(/\{(\d+)(?::[^}]*)?\}/g, (_, i: string) => (e.format?.[+i] && e.format[+i] !== "ignore" ? e.format[+i] : "#"));
  return { text, key: t.ids.join("|") };
}

/** Display text for a stat id. */
export function statText(patch: PatchFile, statId: string): string {
  return statLabel(patch, statId).text;
}

/** Stat ids that can roll on a base (all families of its tier set). */
export function baseStatIds(patch: PatchFile, base: string): Set<string> | null {
  const b = patch.bases[base];
  const set = b ? patch.tier_sets[b.tier_set] : undefined;
  if (!set) return null;
  const ids = new Set<string>();
  for (const fam of Object.values(set)) for (const id of fam.stat_ids) ids.add(id);
  return ids;
}

const better = (a: FarmTier, b: FarmTier): FarmTier => ((TIER_ORDER[a ?? ""] ?? 0) >= (TIER_ORDER[b ?? ""] ?? 0) ? a : b);

export interface FarmQuery {
  itemClass: string;
  /** "" or undefined = any base. */
  base?: string;
  /** "" or undefined = all builds. */
  buildId?: string;
}

export function farmView(patch: PatchFile | null | undefined, daily: DailyFile | null | undefined, q: FarmQuery): FarmView {
  const empty = (e: FarmEmpty, extra: Partial<FarmView> = {}): FarmView => ({
    rows: [],
    empty: e,
    sample_size: null,
    crawl_date: daily?.crawl_date ?? null,
    low_data: false,
    ...extra,
  });
  if (!patch || !daily) return empty("no_snapshot");
  const cls = patch.item_classes[q.itemClass];
  if (!cls || !cls.scored) return empty("not_scored");

  const node = q.buildId ? daily.build_nodes.find((n) => n.id === q.buildId) : daily.build_nodes.find((n) => n.level === "all");
  const nodeById = (id: string) => daily.build_nodes.find((n) => n.id === id && n.level === "all");
  const byNode = daily.demand[q.itemClass] ?? {};
  const sample = node ? (byNode[node.id]?.effective_items ?? null) : null;
  const classLow = !!(node && byNode[node.id]?.low_data);
  const low = !!(node && q.buildId && node.low_data) || classLow;

  const allNode = nodeById("all");
  const useAll = !q.buildId && !!allNode && !!byNode[allNode.id];
  const demandRows = useAll
    ? [...(byNode[allNode!.id].mods)]
        .filter((m) => m.demand > 0)
        .map((m) => ({ stat_id: m.stat_id, demand: m.demand * allNode!.accounts, nodes: [allNode!.id] }))
        .sort((a, b) => b.demand - a.demand || compareIds(a.stat_id, b.stat_id))
    : marketDemand(daily, q.itemClass, q.buildId ? { node_id: q.buildId } : {});
  const allowed = q.base ? baseStatIds(patch, q.base) : null;
  const nodes = new Map<string, DailyBuildNode>(daily.build_nodes.map((n) => [n.id, n]));
  // Denominator for "share of builds": accounts of the contributing nodes that have data for this class.
  const archetypes = daily.build_nodes.filter((n) => n.level === "archetype").map((n) => n.id);
  const scope = q.buildId ? [q.buildId] : archetypes;
  const shareScope = useAll ? [allNode!.id] : scope;
  const scopeAccounts = shareScope.reduce((s, id) => s + (byNode[id] ? (nodes.get(id)?.accounts ?? 0) : 0), 0);

  const rows: FarmRow[] = [];
  const seen = new Set<string>();
  for (const r of demandRows) {
    if (allowed && !allowed.has(r.stat_id)) continue;
    const label = statLabel(patch, r.stat_id);
    if (seen.has(label.key)) continue;
    seen.add(label.key);
    let tier: FarmTier = null;
    let shareSum = 0;
    let top: { id: string; v: number } | null = null;
    for (const id of scope) {
      const n = nodes.get(id);
      const m = byNode[id]?.mods.find((x) => x.stat_id === r.stat_id);
      if (!n || !m) continue;
      if (!byNode[id].low_data) tier = better(tier, m.demand_tier);
      if (!useAll) shareSum += m.share * n.accounts;
      if (q.buildId || !n.shown_on_own || byNode[id].low_data) continue;
      const v = m.demand * byNode[id].effective_items;
      if (!top || v > top.v || (v === top.v && compareIds(id, top.id) < 0)) top = { id, v };
    }
    if (useAll) {
      const am = byNode[allNode!.id].mods.find((x) => x.stat_id === r.stat_id);
      if (am) {
        shareSum = am.share * allNode!.accounts;
        tier = am.demand_tier ?? tier;
      }
    }
    rows.push({
      rank: 0,
      stat_id: r.stat_id,
      text: label.text,
      tier,
      share: scopeAccounts > 0 ? shareSum / scopeAccounts : 0,
      top_build: q.buildId ? "–" : top ? (nodes.get(top.id)?.label ?? top.id) : "All builds",
      top_build_id: top?.id ?? "",
    });
  }
  rows.forEach((r, i) => (r.rank = i + 1));
  if (rows.length === 0) return empty("no_data", { sample_size: sample, low_data: low });
  return { rows, empty: null, sample_size: sample, crawl_date: daily.crawl_date, low_data: low };
}
