import { describe, expect, it } from "vitest";
import { devSnapshot } from "../snapshot/dev-fixtures";
import { dataStatus } from "./status";

const at = (iso: string) => new Date(iso);
describe("dataStatus", () => {
  it("no snapshot", () => expect(dataStatus(null, new Date()).tone).toBe("none"));
  it("ok, amber, red from the crawl date", () => {
    const s = devSnapshot(at("2026-11-24T00:00:00Z")); // crawl 2026-11-23, built 05:00
    const d = (iso: string) => dataStatus(s, at(iso));
    expect(d("2026-11-25T00:00:00Z").tone).toBe("ok");
    expect(d("2026-11-27T00:00:00Z").tone).toBe("amber"); // 4 days > 3
    expect(d("2026-12-05T00:00:00Z").tone).toBe("red"); // > 6 days
    expect(d("2026-11-23T11:00:00Z").text).toContain("updated 6 h ago");
  });
  it("bad dates do not throw", () => {
    const s = devSnapshot();
    s.daily = { ...s.daily, built_at: "nope", crawl_date: "nope" };
    const r = dataStatus(s, new Date());
    expect(r.tone).toBe("ok");
    expect(r.text).not.toContain("updated");
  });
});
