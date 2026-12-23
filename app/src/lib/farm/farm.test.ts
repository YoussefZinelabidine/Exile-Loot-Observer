import { describe, expect, it } from "vitest";
import daily from "../../../../shared/fixtures/snapshot/daily.json";
import patch from "../../../../shared/fixtures/snapshot/patch.json";
import type { DailyFile, PatchFile } from "../snapshot/types";
import { baseOptions, buildOptions, classOptions, farmView, statText } from "./farm";

const d = daily as unknown as DailyFile;
const p = patch as unknown as PatchFile;
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x));

describe("options", () => {
  it("lists classes, bases and build filters", () => {
    expect(classOptions(p).map((c) => c.id)).toContain("Ring");
    expect(classOptions(null)).toEqual([]);
    expect(baseOptions(p, "Ring")).toEqual(["Diamond Ring", "Gold Ring"]);
    const ids = buildOptions(d).map((b) => b.id);
    expect(ids[0]).toBe("");
    expect(ids).toContain("arch:life-attack");
    expect(ids).toContain("arch:life-spell"); // shown on its own, low_data keeps its marker
    expect(buildOptions(d).find((b) => b.id === "arch:life-spell")?.low_data).toBe(true);
    expect(ids).not.toContain("skill:raise-spectre"); // not shown on its own
    expect(buildOptions(null)).toHaveLength(1);
  });
  it("omits nodes that are neither shown on their own nor low data", () => {
    const x = clone(d);
    const n = x.build_nodes.find((n) => n.id === "arch:es-spell")!;
    n.shown_on_own = false;
    n.low_data = false;
    expect(buildOptions(x).map((b) => b.id)).not.toContain("arch:es-spell");
  });
  it("formats stat text", () => {
    expect(statText(p, "base_maximum_life")).toBe("+# to maximum Life");
    expect(statText(p, "unknown_stat")).toBe("unknown_stat");
  });
});

describe("farmView", () => {
  it("ranks by market demand, highest first, with sample size and crawl date", () => {
    const v = farmView(p, d, { itemClass: "Ring" });
    expect(v.empty).toBeNull();
    expect(v.rows.map((r) => r.rank)).toEqual(v.rows.map((_, i) => i + 1));
    expect(v.rows[0].tier).toBe("S");
    expect(v.sample_size).toBe(3700);
    expect(v.crawl_date).toBe("2026-11-23");
    for (const r of v.rows) {
      expect(r.share).toBeGreaterThan(0);
      expect(r.share).toBeLessThanOrEqual(1);
      expect(r.top_build).not.toBe("");
      expect(r.top_build).not.toBe("–");
    }
  });
  it("build filter uses only that node", () => {
    const v = farmView(p, d, { itemClass: "Ring", buildId: "arch:es-spell" });
    expect(v.sample_size).toBe(1554);
    expect(v.rows.every((r) => r.top_build === "–")).toBe(true);
    const sk = farmView(p, d, { itemClass: "Ring", buildId: "skill:lightning-strike" });
    expect(sk.rows.length).toBe(6);
  });
  it("base filter keeps only stats that can roll on the base", () => {
    const all = farmView(p, d, { itemClass: "Ring" });
    const base = farmView(p, d, { itemClass: "Ring", base: "Gold Ring" });
    expect(base.rows.length).toBeLessThanOrEqual(all.rows.length);
  });
  it("marks low data on the node and per class", () => {
    expect(farmView(p, d, { itemClass: "Amulet", buildId: "arch:life-spell" }).low_data).toBe(true);
    expect(farmView(p, d, { itemClass: "Ring" }).low_data).toBe(false);
    const x = clone(d);
    x.demand.Ring["arch:es-spell"].low_data = true;
    expect(farmView(p, x, { itemClass: "Ring", buildId: "arch:es-spell" }).low_data).toBe(true);
  });
  it("breaks ties by stat id", () => {
    const x = clone(d);
    for (const m of x.demand.Ring["arch:life-attack"].mods) m.demand = 0.1;
    const ids = farmView(p, x, { itemClass: "Ring", buildId: "arch:life-attack" }).rows.map((r) => r.stat_id);
    expect(ids).toEqual([...ids].sort());
  });
  it("empty states", () => {
    expect(farmView(null, null, { itemClass: "Ring" }).empty).toBe("no_snapshot");
    expect(farmView(p, d, { itemClass: "ClusterJewel" }).empty).toBe("not_scored");
    const x = clone(p);
    x.item_classes.Ring.scored = false;
    expect(farmView(x, d, { itemClass: "Ring" }).empty).toBe("not_scored");
    const v = farmView(p, d, { itemClass: "Ring", buildId: "arch:life-minion" });
    expect(v.empty).toBe("no_data");
    expect(v.rows).toEqual([]);
    expect(v.sample_size).toBeNull();
  });
});

describe("follow-ups", () => {
  it("default class order", async () => {
    const { defaultClass } = await import("./farm");
    expect(defaultClass([{ id: "Boots", label: "Boots", scored: true }, { id: "Ring", label: "Ring", scored: true }])).toBe("Ring");
    expect(defaultClass([{ id: "Ring", label: "Ring", scored: false }, { id: "Jewel", label: "Jewel", scored: true }])).toBe("Jewel");
  });
  it("All builds uses the 'all' node directly, falls back to archetypes", () => {
    const v = farmView(p, d, { itemClass: "Ring" });
    const all = d.demand.Ring.all.mods.filter((m) => m.demand > 0);
    expect(v.rows).toHaveLength(all.length);
    expect(v.rows[0].stat_id).toBe([...all].sort((a, b) => b.demand - a.demand || (a.stat_id < b.stat_id ? -1 : 1))[0].stat_id);
    const x = clone(d);
    delete x.demand.Ring.all;
    expect(farmView(p, x, { itemClass: "Ring" }).rows.length).toBeGreaterThan(0);
  });
});

describe("review fixes", () => {
  const tr = (ids: string[], english: unknown[]) => ({ ids, english });
  const patchWith = (translations: unknown[]) => ({ ...clone(p), translations }) as unknown as PatchFile;
  it("picks the usable conditioned variant, never an ignored one", () => {
    const x = patchWith([
      tr(["local_physical_damage_+%"], [
        { string: "No Physical Damage", format: ["ignore"], condition: [{ min: 0, max: 0 }] },
        { string: "{0}% increased Physical Damage", format: ["#"], condition: [{ min: 1, max: null }] },
      ]),
    ]);
    expect(statText(x, "local_physical_damage_+%")).toBe("#% increased Physical Damage");
  });
  it("uses the format of the stat's own index in a multi-id translation", () => {
    const x = patchWith([
      tr(["min_d", "max_d"], [{ string: "Adds {0} to {1} Damage", format: ["#", "#"], condition: [{}, {}] }]),
    ]);
    expect(statText(x, "max_d")).toBe("Adds # to # Damage");
  });
  it("dedupes paired stats, higher rank wins", () => {
    const x = patchWith([tr(["min_d", "max_d"], [{ string: "Adds {0} to {1} Damage", format: ["#", "#"], condition: [{}, {}] }])]);
    const y = clone(d);
    const mods = y.demand.Ring.all.mods;
    const tpl = mods[0];
    y.demand.Ring.all.mods = [
      { ...tpl, stat_id: "min_d", demand: 0.9 },
      { ...tpl, stat_id: "max_d", demand: 0.8 },
      { ...tpl, stat_id: "other", demand: 0.1 },
    ];
    const ids = farmView(x, y, { itemClass: "Ring" }).rows.map((r) => r.stat_id);
    expect(ids).toEqual(["min_d", "other"]);
  });
  it("top build skips nodes not shown on their own and low-data nodes", () => {
    const y = clone(d);
    y.demand.Ring["arch:es-spell"].low_data = true;
    const rows = farmView(p, y, { itemClass: "Ring" }).rows;
    expect(rows.every((r) => r.top_build !== "Energy Shield · Spell")).toBe(true);
  });
  it("class-level low data applies to All builds too", () => {
    const y = clone(d);
    y.demand.Ring.all.low_data = true;
    expect(farmView(p, y, { itemClass: "Ring" }).low_data).toBe(true);
  });
});
