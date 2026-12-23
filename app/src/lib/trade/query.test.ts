import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import type { PatchFile } from "../snapshot/types";
import { buildTradeSearch, poedbUrl, tradeMinimum, wikiUrl, type TradeMod } from "./query";

const patch: PatchFile = JSON.parse(readFileSync(resolve(process.cwd(), "../shared/fixtures/snapshot/patch.json"), "utf8"));

const ring = { item_class: "Ring", base: "Diamond Ring", name: null, rarity: "Rare" as const };
const life: TradeMod = { source: "explicit", stat_ids: ["base_maximum_life"], values: [82], text: "+82 to maximum Life" };

function queryOf(url: string) {
  const q = new URL(url).searchParams.get("q")!;
  return JSON.parse(q).query;
}

describe("tradeMinimum", () => {
  it("is 90 % of the shown number, rounded down", () => {
    expect(tradeMinimum(life)).toBe(73); // 73.8
    expect(tradeMinimum({ ...life, text: "+30% to Fire Resistance" })).toBe(27);
    expect(tradeMinimum({ ...life, text: "+10 to maximum Life" })).toBe(9);
  });
  it("is null where a minimum could be wrong", () => {
    expect(tradeMinimum({ ...life, stat_ids: ["a", "b"], values: [1, 2] })).toBeNull(); // hybrid
    expect(tradeMinimum({ ...life, text: "Adds 5 to 10 Cold Damage" })).toBeNull(); // two numbers
    expect(tradeMinimum({ ...life, text: "-5% to Cold Resistance" })).toBeNull(); // a negative mod
    expect(tradeMinimum({ ...life, values: [-12], text: "12% reduced Attack Speed" })).toBeNull();
    expect(tradeMinimum({ ...life, text: "Regenerate Life" })).toBeNull(); // no number
    expect(tradeMinimum({ ...life, text: "+1 to Level" })).toBeNull(); // 0.9 rounds down to 0
  });
});

describe("buildTradeSearch", () => {
  it("builds a link in the right league with the category and the counted mods at 90 %", () => {
    const t = buildTradeSearch({ item: ring, mods: [life], pinBase: false }, patch, "Settlers of Kalguur");
    expect(t.url.startsWith("https://www.pathofexile.com/trade/search/Settlers%20of%20Kalguur?q=")).toBe(true);
    const q = queryOf(t.url);
    expect(q.status.option).toBe("online");
    expect(q.type).toBeUndefined(); // mods decide, not the base
    expect(q.filters.type_filters.filters.category.option).toBe("accessory.ring");
    expect(q.stats).toEqual([
      { type: "and", filters: [{ id: patch.trade_ids["base_maximum_life"].explicit, value: { min: 73 }, disabled: false }] },
    ]);
    expect(t.filters).toBe(1);
    expect(t.summary).toBe("1 mod at 90 % of their values");
    expect(t.missing).toEqual([]);
  });

  it("uses the fractured id for a fractured mod and falls back to the explicit one", () => {
    const frac: TradeMod = { ...life, source: "fractured" };
    const q = queryOf(buildTradeSearch({ item: ring, mods: [frac], pinBase: false }, patch, "L").url);
    expect(q.stats[0].filters[0].id).toBe(patch.trade_ids["base_maximum_life"].fractured);
    const slim = structuredClone(patch);
    delete slim.trade_ids["base_maximum_life"].fractured;
    const q2 = queryOf(buildTradeSearch({ item: ring, mods: [frac], pinBase: false }, slim, "L").url);
    expect(q2.stats[0].filters[0].id).toBe(patch.trade_ids["base_maximum_life"].explicit);
  });

  it("pins the base type when the base itself was a reason", () => {
    const q = queryOf(buildTradeSearch({ item: ring, mods: [life], pinBase: true }, patch, "L").url);
    expect(q.type).toBe("Diamond Ring");
  });

  it("falls back to base type and item class when no counted mod has a trade id (and reports the gap)", () => {
    const bare = structuredClone(patch);
    bare.trade_ids = {};
    const t = buildTradeSearch({ item: ring, mods: [life], pinBase: false }, bare, "L");
    const q = queryOf(t.url);
    expect(q.type).toBe("Diamond Ring");
    expect(q.stats).toBeUndefined();
    expect(q.filters.type_filters.filters.category.option).toBe("accessory.ring");
    expect(t.filters).toBe(0);
    expect(t.summary).toBe("Base type and item class only");
    expect(t.missing).toEqual(["base_maximum_life"]);
  });

  it("searches uniques by name and base", () => {
    const unique = { ...ring, rarity: "Unique" as const, name: "Ventor's Gamble" };
    const q = queryOf(buildTradeSearch({ item: unique, mods: [], pinBase: false }, patch, "L").url);
    expect(q.name).toBe("Ventor's Gamble");
    expect(q.type).toBe("Diamond Ring");
  });

  it("leaves the min out for a hybrid mod and does not repeat a filter", () => {
    const hybrid: TradeMod = { ...life, stat_ids: ["base_maximum_life", "base_maximum_life"], values: [1, 2] };
    const q = queryOf(buildTradeSearch({ item: ring, mods: [hybrid], pinBase: false }, patch, "L").url);
    expect(q.stats[0].filters).toHaveLength(1);
    expect(q.stats[0].filters[0].value).toBeUndefined();
  });

  it("never points anywhere but the trade search page", () => {
    const t = buildTradeSearch({ item: ring, mods: [life], pinBase: false }, patch, "A/B?x=1#y");
    const u = new URL(t.url);
    expect(u.origin + u.pathname.split("/").slice(0, 3).join("/")).toBe("https://www.pathofexile.com/trade/search");
    expect(u.pathname.split("/")).toHaveLength(4); // the league is one encoded segment
    expect(u.hash).toBe("");
  });
});

describe("reference links", () => {
  it("builds wiki and poedb pages", () => {
    expect(wikiUrl("Diamond Ring")).toBe("https://www.poewiki.net/wiki/Diamond_Ring");
    expect(poedbUrl("Diamond Ring")).toBe("https://poedb.tw/us/Diamond_Ring");
    expect(wikiUrl("Ventor's Gamble")).toBe("https://www.poewiki.net/wiki/Ventor's_Gamble");
  });
});

