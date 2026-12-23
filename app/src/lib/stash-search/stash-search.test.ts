import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import type { LoadedSnapshot } from "../snapshot/loader";
import type { DailyFile, PatchFile } from "../snapshot/types";
import {
  atLeastPattern,
  atLeastTwo,
  buildSearch,
  buildsFor,
  combine,
  defaultSelections,
  fragmentKey,
  itemTypes,
  lengthStatus,
  listChoices,
  loosen,
  minimumRoll,
  quote,
  splitSearch,
  termFor,
  type SearchSettings,
} from "./index";
import {
  acknowledge,
  addSaved,
  MAX_SAVED,
  MemoryPrefs,
  parsePrefs,
  publishItems,
  rebuildAll,
  removeSaved,
  renameSaved,
  type SavedSearch,
} from "./saved";

const fixtures = resolve(process.cwd(), "../shared/fixtures/snapshot") + "/";
const patch: PatchFile = JSON.parse(readFileSync(fixtures + "patch.json", "utf8"));
const daily: DailyFile = JSON.parse(readFileSync(fixtures + "daily.json", "utf8"));
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x));
const snap = (p = patch, d = daily): LoadedSnapshot => ({
  patch: p,
  daily: d,
  freshness: {
    league: d.league,
    published_at: "x",
    game_patch: p.game_patch,
    crawl_date: d.crawl_date,
    age_days: 0,
    checked_at: "x",
    source: "cache",
  },
});

describe("atLeastPattern: brute force against 0..999", () => {
  it("matches exactly the numbers >= X for every X from 1 to 300", () => {
    for (let x = 1; x <= 300; x++) {
      const re = new RegExp(`(${atLeastPattern(x)})`);
      for (let n = 0; n <= 999; n++) {
        expect(re.test(String(n)), `x=${x} n=${n} re=${re.source}`).toBe(n >= x);
      }
    }
  }, 30_000);

  it("also holds with text around the number (before and after placement)", () => {
    for (const x of [1, 5, 9, 10, 15, 19, 20, 55, 80, 99, 100, 101, 150, 199, 200, 321, 909, 990]) {
      const before = new RegExp(`(${atLeastPattern(x)}).*o maximum life$`);
      const after = new RegExp(`adds a bonus.*(${atLeastPattern(x)})`);
      for (let n = 0; n <= 999; n++) {
        expect(before.test(`+${n} to maximum life`), `before x=${x} n=${n}`).toBe(n >= x);
        expect(after.test(`adds a bonus of ${n}`), `after x=${x} n=${n}`).toBe(n >= x);
      }
    }
  });

  it("edge cases", () => {
    expect(atLeastPattern(0)).toBe("\\d+");
    expect(atLeastPattern(-4)).toBe("\\d+");
    expect(atLeastPattern(1)).toBe("\\d{2,}|[1-9]");
    expect(atLeastPattern(9)).toBe("\\d{2,}|9");
    expect(atLeastPattern(10)).toBe("\\d{3,}|[2-9]\\d|1\\d");
    expect(atLeastPattern(99)).toBe("\\d{3,}|99");
    expect(atLeastPattern(7.2)).toBe(atLeastPattern(8)); // rounded up
    expect(atLeastPattern(100)).toBe("\\d{4,}|[2-9]\\d{2}|1[1-9]\\d|10\\d");
  });

  it("stays short and lower-case", () => {
    for (const x of [1, 12, 78, 350, 999]) {
      const p = atLeastPattern(x);
      expect(p.length).toBeLessThan(40);
      expect(p).not.toMatch(/[A-Z]/);
    }
  });
});

describe("quoting and match modes", () => {
  it("quotes a term and writes a leading space as \\s", () => {
    expect(quote("o maximum life$")).toBe('"o maximum life$"');
    expect(quote(" life")).toBe('"\\slife"');
    expect(quote("a b")).toBe('"a b"');
  });

  it("any = one quoted alternation, all = space-separated quoted terms", () => {
    expect(combine(["a b", "c d", "e f"], "any")).toBe('"a b|c d|e f"');
    expect(combine(["a b", "c d"], "all")).toBe('"a b" "c d"');
    expect(combine(["a b"], "all")).toBe('"a b"');
    expect(combine([], "any")).toBe("");
  });

  // The game ANDs space-separated quoted terms; each term is a regex tried against the item text.
  const gameMatch = (search: string, text: string, flags = "") => {
    const terms = [...search.matchAll(/"([^"]*)"/g)].map((m) => m[1].replace(/^\\s/, " "));
    return terms.every((t) => new RegExp(t, flags).test(text));
  };
  const variants = ["", "s"];

  it("at least 2 is checked by running the terms on multi-line mod lists", () => {
    const terms = ["life", "fire res", "cold res", "mana"];
    const search = combine(terms, "atleast2");
    expect(search).not.toContain("(?=");
    const lists: [string[], boolean][] = [
      [["life"], false],
      [["fire res"], false],
      [["life", "fire res"], true],
      [["mana", "life"], true],
      [["cold res", "mana"], true],
      [["fire res", "cold res", "mana"], true],
      [["nothing"], false],
    ];
    for (const flags of variants)
      for (const [mods, expected] of lists) {
        const text = ["Item Level: 84", ...mods, "Corrupted"].join("\n");
        expect(gameMatch(search, text, flags), `${mods} /${flags}`).toBe(expected);
      }
  });

  it("at least 2 with two terms needs both; with one it is that term", () => {
    expect(gameMatch(combine(["a", "b"], "atleast2"), "a")).toBe(false);
    expect(gameMatch(combine(["a", "b"], "atleast2"), "b\na")).toBe(true);
    expect(combine(["a b"], "atleast2")).toBe('"a b"');
  });

  it("an alternation inside one term does not leak into the others (at least 2)", () => {
    const search = combine(["x|y", "z"], "atleast2");
    expect(gameMatch(search, "x")).toBe(false);
    expect(gameMatch(search, "y\nz")).toBe(true);
    expect(gameMatch(search, "x\ny")).toBe(false);
  });

  it("any / all work on multi-line text", () => {
    for (const flags of variants) {
      const text = "Item Level: 84\nlife\nfire res";
      expect(gameMatch(combine(["life", "mana"], "any"), text, flags)).toBe(true);
      expect(gameMatch(combine(["life", "mana"], "all"), text, flags)).toBe(false);
      expect(gameMatch(combine(["life", "fire res"], "all"), text, flags)).toBe(true);
    }
  });

  it("a roll limit only reads the number on its own mod line, even after 'Item Level: 84'", () => {
    const fragment = { id: "x", stat_ids: ["s"], text: "# to maximum life", regex: "o maximum life$", number: { before: "x" } } as never;
    const t = termFor(fragment, 90);
    for (const flags of variants) {
      const re = new RegExp(t.regex, flags + "m");
      expect(re.test("Item Level: 84\n+95 to maximum life"), flags).toBe(true);
      expect(re.test("Item Level: 84\n+85 to maximum life"), flags).toBe(false);
      expect(re.test("Item Level: 99\n+10 to maximum life"), flags).toBe(false);
    }
  });
});

describe("length", () => {
  it("status thresholds: amber from 230, red above 250", () => {
    expect(lengthStatus(0)).toBe("empty");
    expect(lengthStatus(229)).toBe("ok");
    expect(lengthStatus(230)).toBe("amber");
    expect(lengthStatus(250)).toBe("amber");
    expect(lengthStatus(251)).toBe("over");
  });
});

const ring: SearchSettings = {
  itemClass: "Ring",
  buildId: "arch:life-attack",
  selections: [],
  mode: "any",
  showAll: false,
};

describe("choices", () => {
  it("lists core mods sorted by tier then demand, with the top 3 ticked", () => {
    const { choices } = listChoices(patch, daily, "Ring", "arch:life-attack", false);
    expect(choices.length).toBeGreaterThan(2);
    expect(choices.every((c) => c.core)).toBe(true);
    const rank = { S: 0, A: 1, B: 2 } as const;
    const ranks = choices.map((c) => (c.demandTier ? rank[c.demandTier] : 3));
    expect(ranks).toEqual([...ranks].sort((a, b) => a - b));
    const sel = defaultSelections(choices);
    expect(sel).toHaveLength(3);
    expect(sel.map((s) => s.key)).toEqual(choices.slice(0, 3).map((c) => c.key));
    expect(sel.every((s) => s.minRoll === "gate")).toBe(true);
  });

  it("'Show all mods' adds the class's other fragments after the core ones", () => {
    const core = listChoices(patch, daily, "Ring", "arch:life-attack", false).choices;
    const all = listChoices(patch, daily, "Ring", "arch:life-attack", true).choices;
    expect(all.length).toBe(patch.search_fragments["Ring"].length);
    expect(all.slice(0, core.length)).toEqual(core);
    expect(all.slice(core.length).every((c) => !c.core)).toBe(true);
    expect(new Set(all.map((c) => c.key)).size).toBe(all.length);
  });

  it("offers the item types and builds of the data", () => {
    expect(itemTypes(patch).map((t) => t.id)).toContain("Ring");
    expect(buildsFor(daily, "Ring").map((b) => b.id)).toContain("arch:life-attack");
  });

  it("counts core mods that have no fragment", () => {
    const d = clone(daily);
    d.demand["Ring"]["arch:life-attack"].mods.push({ stat_id: "no_such_stat", core: true, demand: 9, demand_low: 9, share: 0.5, effective_obs: 20, demand_tier: "S" });
    expect(listChoices(patch, d, "Ring", "arch:life-attack", false).unmatched).toBe(1);
  });
});

describe("minimum roll", () => {
  const stat = "base_maximum_life";
  it("any roll has no limit; best >= top 2 >= gate", () => {
    const get = (m: Parameters<typeof minimumRoll>[4]) => minimumRoll(patch, daily, "Ring", stat, m);
    expect(get("any")).toBeNull();
    const [best, top2, gate] = [get("best"), get("top2"), get("gate")];
    expect(best).not.toBeNull();
    expect(best!).toBeGreaterThanOrEqual(top2!);
    expect(top2!).toBeGreaterThanOrEqual(gate!);
  });

  it("is null for a stat without a ladder", () => {
    expect(minimumRoll(patch, daily, "Ring", "no_such_stat", "best")).toBeNull();
  });

  it("the verdict's gate follows the daily file's tier gate", () => {
    const d = clone(daily);
    d.params.tier_gate = { top_fraction: 0.01, always_top_tiers: 1 };
    expect(minimumRoll(patch, d, "Ring", stat, "gate")).toBe(minimumRoll(patch, d, "Ring", stat, "best"));
  });
});

describe("termFor places the number by the fragment's number placement", () => {
  const frag = (regex: string, number: { before?: number[]; on?: number[]; after?: number[] }) => ({
    stat_ids: ["s"] as [string],
    affix: "prefix" as const,
    category: "prefix",
    text: "t",
    regex,
    number: { before: [], on: [], after: [], ...number },
  });

  it("before: the number pattern, then the fragment", () => {
    const t = termFor(frag("o maximum life$", { before: [0] }), 80);
    expect(t.rolled).toBe(true);
    const re = new RegExp(t.regex);
    expect(re.test("+80 to maximum life")).toBe(true);
    expect(re.test("+79 to maximum life")).toBe(false);
    expect(re.test("+110 to maximum life")).toBe(true);
  });

  it("on: replaces the fragment's own digit run", () => {
    const t = termFor(frag("\\d+ to maximum ene", { on: [0] }), 40);
    const re = new RegExp(t.regex);
    expect(re.test("+40 to maximum energy shield")).toBe(true);
    expect(re.test("+39 to maximum energy shield")).toBe(false);
    expect(t.regex).not.toContain("\\d+ to");
  });

  it("on with [\\d.]+ and an anchor", () => {
    const t = termFor(frag("^\\+[\\d.]+% to all elemental resistances$", { on: [0] }), 10);
    const re = new RegExp(t.regex);
    expect(re.test("+10% to all elemental resistances")).toBe(true);
    expect(re.test("+9% to all elemental resistances")).toBe(false);
  });

  it("after: the fragment, then the number", () => {
    const t = termFor(frag("regenerate", { after: [0] }), 3);
    const re = new RegExp(t.regex);
    expect(re.test("regenerate 3")).toBe(true);
    expect(re.test("regenerate 2")).toBe(false);
  });

  it("no placement or no limit: the plain fragment, and the reason", () => {
    expect(termFor(frag("abc", {}), 5)).toMatchObject({ regex: "abc", rolled: false });
    expect(termFor(frag("abc", {}), 5).note).toBeTruthy();
    expect(termFor(frag("abc", { before: [0] }), null)).toMatchObject({ regex: "abc", rolled: false, note: null });
    // an anchored fragment cannot take a number in front
    expect(termFor(frag("^abc", { before: [0] }), 5).rolled).toBe(false);
  });
});

describe("buildSearch", () => {
  const settings = (mode: SearchSettings["mode"], minRoll: "gate" | "any" = "any"): SearchSettings => {
    const { choices } = listChoices(patch, daily, "Ring", "arch:life-attack", false);
    return { ...ring, mode, selections: defaultSelections(choices).map((s) => ({ ...s, minRoll })) };
  };

  it("is empty with nothing ticked", () => {
    expect(buildSearch(patch, daily, ring)).toMatchObject({ search: "", length: 0, status: "empty" });
  });

  it("any: one quoted alternation of the ticked fragments", () => {
    const b = buildSearch(patch, daily, settings("any"));
    expect(b.search.startsWith('"')).toBe(true);
    expect(b.search.endsWith('"')).toBe(true);
    expect(b.search.split("|")).toHaveLength(3);
    expect(b.length).toBe(b.search.length);
    expect(b.status).toBe("ok");
  });

  it("all: one quoted term per mod", () => {
    const b = buildSearch(patch, daily, settings("all"));
    expect(b.search.match(/"/g)).toHaveLength(6);
  });

  it("at least 2 uses one quoted term per mod, no lookaheads", () => {
    const b = buildSearch(patch, daily, settings("atleast2"));
    expect(b.search).not.toContain("(?=");
    expect(b.search.match(/"/g)).toHaveLength(6);
  });

  it("is lower-case apart from nothing (the game search is lower-case)", () => {
    for (const mode of ["any", "all", "atleast2"] as const) {
      expect(buildSearch(patch, daily, settings(mode, "gate")).search).not.toMatch(/[A-Z]/);
    }
  });

  it("roll limits make the string longer; loosen takes them away", () => {
    const rolled = buildSearch(patch, daily, settings("any", "gate"));
    const plain = buildSearch(patch, daily, settings("any", "any"));
    expect(rolled.length).toBeGreaterThan(plain.length);
    expect(buildSearch(patch, daily, loosen(settings("any", "gate"))).search).toBe(plain.search);
  });

  it("drops ticks that no longer exist after a patch", () => {
    const s = settings("any");
    s.selections.push({ key: "gone|gone", minRoll: "any" });
    const b = buildSearch(patch, daily, s);
    expect(b.dropped).toEqual(["gone|gone"]);
    expect(b.terms).toHaveLength(3);
  });

  it("a string over 250 is marked over, and 'split' gives two that fit", () => {
    const p = clone(patch);
    // long fragments so that all ticked mods together are over the limit
    const frags = p.search_fragments["Ring"];
    for (const f of frags) f.regex = "x".repeat(40) + f.regex;
    const { choices } = listChoices(p, daily, "Ring", "arch:life-attack", true);
    const s: SearchSettings = { ...ring, mode: "any", showAll: true, selections: choices.slice(0, 8).map((c) => ({ key: c.key, minRoll: "any" as const })) };
    const whole = buildSearch(p, daily, s);
    expect(whole.length).toBeGreaterThan(250);
    expect(whole.status).toBe("over");
    const halves = splitSearch(p, daily, s);
    expect(halves).not.toBeNull();
    for (const h of halves!) {
      expect(h.length).toBeLessThanOrEqual(250);
      expect(h.length).toBeGreaterThan(0);
    }
    // every ticked mod is in one of the two
    expect(halves![0].terms.length + halves![1].terms.length).toBe(8);
  });

  it("split fails when a half would still be too long, and for a single mod", () => {
    const p = clone(patch);
    for (const f of p.search_fragments["Ring"]) f.regex = "y".repeat(140) + f.regex;
    const { choices } = listChoices(p, daily, "Ring", "arch:life-attack", true);
    const s: SearchSettings = { ...ring, mode: "any", showAll: true, selections: choices.slice(0, 4).map((c) => ({ key: c.key, minRoll: "any" as const })) };
    expect(splitSearch(p, daily, s)).toBeNull();
    expect(splitSearch(patch, daily, { ...s, selections: s.selections.slice(0, 1) })).toBeNull();
  });
});

describe("saved searches", () => {
  const entry = (name: string) => ({ name, settings: ring, lastString: null });
  const fill = (n: number) => {
    let list: SavedSearch[] = [];
    for (let i = 0; i < n; i++) {
      const r = addSaved(list, entry(`S${i}`));
      expect(r.kind).toBe("added");
      list = r.list;
    }
    return list;
  };

  it("holds five; the sixth asks which to replace", () => {
    const five = fill(MAX_SAVED);
    expect(five).toHaveLength(5);
    const ask = addSaved(five, entry("Sixth"));
    expect(ask.kind).toBe("needs_replace");
    expect(ask.list).toEqual(five);
    const done = addSaved(five, entry("Sixth"), five[2].id);
    expect(done.kind).toBe("replaced");
    expect(done.list).toHaveLength(5);
    expect(done.list[2].name).toBe("Sixth");
    expect(done.list[2].id).toBe(five[2].id);
    expect(addSaved(five, entry("Sixth"), "nope").kind).toBe("needs_replace");
  });

  it("ids stay unique after removing one", () => {
    let list = fill(3);
    list = removeSaved(list, list[0].id);
    const r = addSaved(list, entry("New"));
    expect(new Set(r.list.map((s) => s.id)).size).toBe(r.list.length);
  });

  it("names are trimmed, cut and never empty", () => {
    const r = addSaved([], entry("  " + "n".repeat(100) + "  "));
    expect(r.list[0].name).toHaveLength(40);
    expect(addSaved([], entry("   ")).list[0].name).toBe("Saved search");
    expect(renameSaved(r.list, r.list[0].id, " X ")[0].name).toBe("X");
    expect(renameSaved(r.list, r.list[0].id, "  ")[0].name).toHaveLength(40);
  });

  it("stores the settings, not the string, and copies them", () => {
    const s: SearchSettings = { ...ring, selections: [{ key: "k", minRoll: "top2" }] };
    const r = addSaved([], { name: "A", settings: s, lastString: '"x"' });
    s.selections[0].minRoll = "any";
    expect(r.list[0].settings.selections[0].minRoll).toBe("top2");
    expect(Object.keys(r.list[0])).not.toContain("search");
  });

  const saved = (): SavedSearch[] => {
    const { choices } = listChoices(patch, daily, "Ring", "arch:life-attack", false);
    const settings: SearchSettings = { ...ring, selections: defaultSelections(choices) };
    return addSaved([], { name: "Life ring", settings, lastString: null }).list;
  };

  it("rebuilds from the snapshot; the first build only records the string", () => {
    const [r] = rebuildAll(saved(), snap());
    expect(r.built!.search.length).toBeGreaterThan(0);
    expect(r.saved.lastString).toBe(r.built!.search);
    expect(r.saved.updatedForPatch).toBeNull();
  });

  it("notes 'updated for patch' when the rebuilt string differs, and keeps it until acknowledged", () => {
    const first = rebuildAll(saved(), snap())[0].saved;
    const p2 = clone(patch);
    p2.game_patch = "9.9.9";
    for (const f of p2.search_fragments["Ring"]) f.regex = f.regex + "z";
    const second = rebuildAll([first], snap(p2, daily))[0];
    expect(second.saved.updatedForPatch).toBe("9.9.9");
    expect(second.saved.lastString).toBe(second.built!.search);
    // same data again: the note stays
    expect(rebuildAll([second.saved], snap(p2, daily))[0].saved.updatedForPatch).toBe("9.9.9");
    // acknowledged: gone
    const ack = acknowledge([second.saved], second.saved.id);
    expect(rebuildAll(ack, snap(p2, daily))[0].saved.updatedForPatch).toBeNull();
  });

  it("no change, no note", () => {
    const first = rebuildAll(saved(), snap())[0].saved;
    expect(rebuildAll([first], snap())[0].saved.updatedForPatch).toBeNull();
  });

  it("a build or item type that is gone keeps its settings and has no string; no snapshot changes nothing", () => {
    const first = rebuildAll(saved(), snap())[0].saved;
    const d2 = clone(daily);
    delete d2.demand["Ring"]["arch:life-attack"];
    const r = rebuildAll([first], snap(patch, d2))[0];
    expect(r.built).toBeNull();
    expect(r.saved).toEqual(first);
    expect(rebuildAll([first], null)[0].saved).toEqual(first);
  });

  it("publishes the strings Rust may apply, and an empty string for one that cannot be", () => {
    const list = saved();
    const ok = rebuildAll(list, snap());
    expect(publishItems(ok)[0]).toEqual({ name: "Life ring", search: ok[0].built!.search });
    expect(publishItems(rebuildAll(list, null))[0].search).toBe("");
    const long = clone(ok);
    long[0].built!.length = 251;
    expect(publishItems(long)[0].search).toBe("");
  });

  it("reads prefs defensively and stores them", async () => {
    expect(parsePrefs(null)).toEqual({ searches: [], hotkeys: false, overlayList: false });
    expect(parsePrefs({ searches: [{ nope: 1 }, ...saved()], hotkeys: true, overlayList: "yes" })).toMatchObject({
      hotkeys: true,
      overlayList: false,
    });
    expect(parsePrefs({ searches: [{ nope: 1 }, ...saved()] }).searches).toHaveLength(1);
    const six = Array.from({ length: 6 }, () => saved()[0]);
    expect(parsePrefs({ searches: six }).searches).toHaveLength(5);
    const mem = new MemoryPrefs();
    await mem.save({ searches: saved(), hotkeys: true, overlayList: false });
    expect((await mem.load()).searches).toHaveLength(1);
  });
});

describe("review fixes (P4-F3)", () => {
  it("prefers an exact single-stat fragment over a hybrid one", () => {
    const p = clone(patch);
    const sid = "base_maximum_life";
    const frs = p.search_fragments["Ring"];
    const exact = frs.find((f) => f.stat_ids.length === 1 && f.stat_ids[0] === sid)!;
    frs.unshift({ ...exact, stat_ids: [sid, "base_maximum_mana"], text: "hybrid # life and mana", regex: "hybrid" });
    const { choices } = listChoices(p, daily, "Ring", "arch:life-attack", false);
    expect(choices.find((c) => c.statId === sid)!.fragment.text).toBe(exact.text);
  });

  it("no roll limit for a hybrid fragment, with a note", () => {
    const p = clone(patch);
    const { choices } = listChoices(p, daily, "Ring", "arch:life-attack", false);
    const c = choices[0];
    for (const f of p.search_fragments["Ring"]) if (fragmentKey(f) === c.key) f.stat_ids = [...f.stat_ids, "other_stat"];
    const frag = p.search_fragments["Ring"].find((f) => f.stat_ids.includes("other_stat"))!;
    const b = buildSearch(p, daily, {
      itemClass: "Ring",
      buildId: "arch:life-attack",
      selections: [{ key: fragmentKey(frag), minRoll: "best" }],
      mode: "any",
      showAll: false,
    });
    expect(b.terms[0].rolled).toBe(false);
    expect(b.terms[0].note).toBe("no roll limit for a hybrid mod");
  });

  it("no roll limit when a handler does not show whole numbers", () => {
    const p = clone(patch);
    const t = p.translations.find((x) => x.ids.length === 1 && x.ids[0] === "base_maximum_life")!;
    t.english[0].index_handlers = [["per_minute_to_per_second"]];
    expect(minimumRoll(p, daily, "Ring", "base_maximum_life", "best")).toBeNull();
    t.english[0].index_handlers = [["negate"]];
    expect(minimumRoll(p, daily, "Ring", "base_maximum_life", "best")).toBeNull(); // factor < 0
  });

  it("roll-limit templates use [^\\d]* between number and text", () => {
    const frag = (number: unknown, regex: string) => ({ id: "x", stat_ids: ["s"], text: "#", regex, number }) as never;
    expect(termFor(frag({ before: "x" }, "life"), 90).regex).toContain("[^\\d]*life");
    expect(termFor(frag({ after: "x" }, "life"), 90).regex).toMatch(/^life\[\^\\d\]\*\(/);
  });
});
