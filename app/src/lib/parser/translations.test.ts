import { describe, expect, it } from "vitest";
import type { PatchFile } from "../snapshot/types";
import { matchStatLine } from "./translations";

function patchWith(ids: string[], format: string[], text: string, cond: object[]): PatchFile {
  return {
    translations: [
      {
        ids,
        english: [{ string: text, format, condition: cond, index_handlers: ids.map(() => []) }],
      },
    ],
  } as unknown as PatchFile;
}

describe("flag translations (P4-B4)", () => {
  it("a lone stat with no number and no condition reads as 1", () => {
    const patch = patchWith(["flag_stat"], ["ignore"], "Immune to Foo", [{}]);
    const found = matchStatLine(patch, "Immune to Foo");
    expect(found).toHaveLength(1);
    expect(found[0].stat_ids).toEqual(["flag_stat"]);
    expect(found[0].values).toEqual([1]);
  });

  it("a hidden helper stat in a group stays hidden", () => {
    const patch = patchWith(["a", "b"], ["ignore", "ignore"], "Immune to Foo", [{}, {}]);
    expect(matchStatLine(patch, "Immune to Foo")).toEqual([]);
  });
});

describe("flag rule limits (P4-B4)", () => {
  it("a lone stat whose condition has a min or max that allows 0 is not a flag", () => {
    const patch = patchWith(["s"], ["ignore"], "Immune to Foo", [{ min: 0, max: 5 }]);
    expect(matchStatLine(patch, "Immune to Foo")).toEqual([]);
    const lower = patchWith(["s"], ["ignore"], "Immune to Foo", [{ min: 2, max: null }]);
    expect(matchStatLine(lower, "Immune to Foo")[0].values).toEqual([2]); // the old min rule, not 1
  });
});
