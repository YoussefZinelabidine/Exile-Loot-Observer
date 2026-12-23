// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from "@testing-library/svelte";
import { afterEach, describe, expect, it } from "vitest";
import { devSnapshot } from "../lib/snapshot/dev-fixtures";
import { setSnapshot } from "../lib/snapshot/source";
import WhatToFarm from "./WhatToFarm.svelte";

afterEach(() => {
  cleanup();
  setSnapshot(null);
});

describe("WhatToFarm", () => {
  it("shows the no-snapshot state", () => {
    render(WhatToFarm);
    expect(screen.getByTestId("empty-no-snapshot")).toBeTruthy();
  });
  it("ranks mods with sample size and crawl date", () => {
    setSnapshot(devSnapshot());
    render(WhatToFarm);
    expect(screen.getAllByTestId("farm-row").length).toBeGreaterThan(3);
    expect(screen.getByTestId("sample-line").textContent).toContain("2026-11-23");
    expect(screen.getByTestId("sample-line").textContent).toContain("3,700");
    expect(screen.getByTestId("sample-line").textContent).toContain("players wearing");
  });
  it("filters by build and shows the low data marker", async () => {
    setSnapshot(devSnapshot());
    render(WhatToFarm);
    await fireEvent.change(screen.getByTestId("select-class"), { target: { value: "Amulet" } });
    await fireEvent.change(screen.getByTestId("select-build"), { target: { value: "arch:life-spell" } });
    expect(screen.getByTestId("low-data")).toBeTruthy();
    expect(screen.getAllByTestId("farm-row")).toHaveLength(6);
  });
  it("shows the no-data state for a build without data", async () => {
    setSnapshot(devSnapshot());
    render(WhatToFarm);
    await fireEvent.change(screen.getByTestId("select-class"), { target: { value: "Ring" } });
    await fireEvent.change(screen.getByTestId("select-build"), { target: { value: "arch:life-minion" } });
    expect(screen.getByTestId("empty-no-data")).toBeTruthy();
  });
});

describe("WhatToFarm limits", () => {
  it("caps at 30 rows with a toggle", async () => {
    const snap = devSnapshot();
    const d = JSON.parse(JSON.stringify(snap.daily));
    const mods = Array.from({ length: 40 }, (_, i) => ({ stat_id: `s${String(i).padStart(2, "0")}`, core: false, demand: 1 - i / 100, demand_low: 0, share: 0.1, effective_obs: 5, demand_tier: "B" }));
    d.demand.Ring.all.mods = mods;
    setSnapshot({ ...snap, daily: d });
    render(WhatToFarm);
    expect(screen.getAllByTestId("farm-row")).toHaveLength(30);
    await fireEvent.click(screen.getByTestId("toggle-all"));
    expect(screen.getAllByTestId("farm-row")).toHaveLength(40);
  });
});
