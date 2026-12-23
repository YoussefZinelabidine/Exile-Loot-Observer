import type { ParsedItem, ParsedMod } from "../parser/types";
import type { PatchFile } from "../snapshot/types";

// "Open trade search" (job P4-F1): builds the trade-site URL for an item. Pure: the app only OPENS the URL in the
// player's own browser (tauri-plugin-opener); it never calls the trade site itself.

export const TRADE_SEARCH_BASE = "https://www.pathofexile.com/trade/search/";
/** Counted mods are searched at this share of their value, rounded down (design: "slightly lowered values"). */
export const TRADE_VALUE_FACTOR = 0.9;

/** One mod that counted for the verdict: what the query needs from it. */
export interface TradeMod {
  source: ParsedMod["source"];
  stat_ids: string[];
  values: number[];
  /** The mod as displayed ("+82 to maximum Life"); the number shown here is the one the trade site filters on. */
  text: string;
}

export interface TradeInput {
  item: Pick<ParsedItem, "item_class" | "base" | "name" | "rarity">;
  /** Mods that counted for the verdict (explicit and fractured ones). */
  mods: TradeMod[];
  /** Add the base type to the search (the base itself was a reason for the verdict). */
  pinBase: boolean;
}

export interface TradeSearch {
  url: string;
  /** Mod filters in the query (0 = base type and item class only). */
  filters: number;
  /** What the query is built from, for the button's tooltip: "3 mods at 90 % of their values" and so on. */
  summary: string;
  /** Counted stats that have no trade id in the patch file (left out of the query). */
  missing: string[];
}

interface StatFilter {
  id: string;
  value?: { min: number };
  disabled: false;
}

/** The numbers in a displayed mod line ("+82 to maximum Life" -> [82]; "Adds 5 to 10 Damage" -> [5, 10]). */
function numbersIn(text: string): number[] {
  return [...text.matchAll(/\d+(?:\.\d+)?/g)].map((m) => Number(m[0]));
}

/**
 * The trade filter minimum for a mod, or null when none is safe. Trade values are display numbers, while the parsed
 * values are raw stat units (a display conversion may sit between them). So the minimum comes from the number in the
 * displayed line, and only when the mod is one stat with one number; hybrid mods, ranges and zero or negative values
 * are searched without a minimum (a looser search is the safe direction).
 */
export function tradeMinimum(mod: TradeMod): number | null {
  if (mod.stat_ids.length !== 1 || mod.values.length !== 1) return null;
  const shown = numbersIn(mod.text);
  if (shown.length !== 1 || !(shown[0] > 0) || !(mod.values[0] > 0) || /^\s*-|\b(reduced|less)\b/i.test(mod.text)) return null;
  const min = Math.floor(shown[0] * TRADE_VALUE_FACTOR + 1e-9);
  return min > 0 ? min : null;
}

function tradeIdFor(patch: PatchFile, statId: string, source: ParsedMod["source"]): string | null {
  const ids = patch.trade_ids?.[statId];
  if (!ids) return null;
  if (source === "fractured") return ids.fractured ?? ids.explicit ?? null;
  if (source === "crafted") return ids.crafted ?? ids.explicit ?? null;
  if (source === "implicit") return ids.implicit ?? null;
  return ids.explicit ?? null;
}

export function buildTradeSearch(input: TradeInput, patch: PatchFile, league: string): TradeSearch {
  const filters: StatFilter[] = [];
  const missing: string[] = [];
  const seen = new Set<string>();
  for (const mod of input.mods) {
    const min = tradeMinimum(mod);
    for (const statId of mod.stat_ids) {
      const id = tradeIdFor(patch, statId, mod.source);
      if (!id) {
        missing.push(statId);
        continue;
      }
      if (seen.has(id)) continue;
      seen.add(id);
      filters.push(min === null ? { id, disabled: false } : { id, value: { min }, disabled: false });
    }
  }

  const category = patch.item_classes[input.item.item_class]?.trade_category;
  const query: Record<string, unknown> = { status: { option: "online" } };
  const sort = { price: "asc" };
  // With mods the search is "this kind of item with these mods"; without any it falls back to the exact base type
  // (and the unique's name), so the player still lands on something useful.
  const useBase = input.pinBase || filters.length === 0 || input.item.rarity === "Unique";
  if (useBase) query.type = input.item.base;
  if (input.item.rarity === "Unique" && input.item.name) query.name = input.item.name;
  if (filters.length > 0) query.stats = [{ type: "and", filters }];
  if (category) query.filters = { type_filters: { filters: { category: { option: category } } } };

  const url = `${TRADE_SEARCH_BASE}${encodeURIComponent(league)}?q=${encodeURIComponent(JSON.stringify({ query, sort }))}`;
  const summary =
    filters.length === 0
      ? `Base type${category ? " and item class" : ""} only`
      : `${filters.length} mod${filters.length === 1 ? "" : "s"} at ${Math.round(TRADE_VALUE_FACTOR * 100)} % of their values`;
  return { url, filters: filters.length, summary, missing };
}

/** https://www.poewiki.net/wiki/<name>: spaces become underscores, the rest is percent-encoded. */
export function wikiUrl(name: string): string {
  return `https://www.poewiki.net/wiki/${encodeURIComponent(name.trim().replace(/\s+/g, "_"))}`;
}

/** https://poedb.tw/us/<name>, the English poedb page. */
export function poedbUrl(name: string): string {
  return `https://poedb.tw/us/${encodeURIComponent(name.trim().replace(/\s+/g, "_"))}`;
}
