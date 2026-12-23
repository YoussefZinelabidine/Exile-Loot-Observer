import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import type { PatchFile } from "../snapshot/types";
import { parseItem } from "./index";

const fixtures = fileURLToPath(new URL("../../../../shared/fixtures/", import.meta.url));
const here = fileURLToPath(new URL("./fixtures/", import.meta.url));
const basePatch: PatchFile = JSON.parse(readFileSync(fixtures + "snapshot/patch.json", "utf8"));

const doc = (...sections: string[]) => sections.join("\n--------\n");
const ring = (...extra: string[]) =>
  doc("Item Class: Rings\nRarity: Rare\nGale Coil\nDiamond Ring", "Item Level: 84", ...extra);

/** The text "+# to Zork" read as a stat the ring's ladders use (base_maximum_life) or one only the text knows. */
function patchWithTwoReadings(): PatchFile {
  const patch = structuredClone(basePatch);
  const entry = (id: string) =>
    ({
      ids: [id],
    english: [
      {
        string: "{0} to Zork",
        format: ["+#"],
        condition: [{ min: null, max: null, negated: null }],
        index_handlers: [[]],
      },
    ],
    }) as unknown as PatchFile["translations"][number];
  patch.translations.unshift(entry("text_only_stat"), entry("base_maximum_life"));
  return patch;
}

describe("several readings of one text prefer the stats the patch uses (P4-B4)", () => {
  const patch = patchWithTwoReadings();

  it("implicit branch", () => {
    const r = parseItem(ring("{ Implicit Modifier }\n+6 to Zork (implicit)"), patch);
    expect(r.unrecognised).toEqual([]);
    expect(r.mods.map((m) => m.stat_ids)).toEqual([["base_maximum_life"]]);
  });

  it("crafted branch", () => {
    const r = parseItem(ring('{ Master Crafted Prefix Modifier "Upgraded" (Rank: 1) }\n+6 to Zork (crafted)'), patch);
    expect(r.unrecognised).toEqual([]);
    expect(r.mods.map((m) => [m.source, m.stat_ids])).toEqual([["crafted", ["base_maximum_life"]]]);
  });

  it("with no primary reading, all readings stay (ambiguous -> unrecognised)", () => {
    const loose = structuredClone(patch);
    loose.translations = loose.translations.filter((t) => t.ids[0] !== "base_maximum_life" || t.english[0].string === "{0} to Zork");
    loose.translations.unshift({ ...loose.translations[0], ids: ["other_text_only"] });
    loose.translations = loose.translations.filter((t) => t.ids[0] !== "base_maximum_life");
    const r = parseItem(ring("{ Implicit Modifier }\n+6 to Zork (implicit)"), loose);
    expect(r.mods).toEqual([]);
    expect(r.unrecognised).toHaveLength(1);
  });
});

describe("real-patch extract: Imbued Wand", () => {
  const wand: PatchFile = JSON.parse(readFileSync(here + "imbued-wand-patch.json", "utf8"));

  it("a crafted 'Cannot roll Caster Modifiers' is the bench meta mod, not the Kinetic Wand implicit", () => {
    const text = doc(
      "Item Class: Wands\nRarity: Rare\nDoom Song\nImbued Wand",
      "Item Level: 84",
      "{ Implicit Modifier }\n25(20-30)% increased Spell Damage (implicit)",
      '{ Master Crafted Prefix Modifier "Upgraded" (Rank: 1) }\nCannot roll Caster Modifiers (crafted)',
    );
    const r = parseItem(text, wand);
    expect(r.unrecognised).toEqual([]);
    const crafted = r.mods.find((m) => m.source === "crafted");
    expect(crafted?.stat_ids).toEqual(["item_generation_cannot_roll_caster_affixes"]);
  });
});
