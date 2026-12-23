// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/svelte";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { CheckActions } from "./actions";
import CheckItem from "../../screens/CheckItem.svelte";
import { setSnapshot, snapshotSource } from "../snapshot/source";
import type { LoadedSnapshot } from "../snapshot/loader";
import type { DailyFile, PatchFile } from "../snapshot/types";
import CheckResult from "./CheckResult.svelte";
import { evaluateItem } from "./evaluate";

// jsdom changes import.meta.url, so the path is taken from the working directory (vitest runs in app/).
const fixtures = resolve(process.cwd(), "../shared/fixtures") + "/";
const read = (p: string) => readFileSync(fixtures + p, "utf8");
const patch: PatchFile = JSON.parse(read("snapshot/patch.json"));
const daily: DailyFile = JSON.parse(read("snapshot/daily.json"));
const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x));

const snapshotOf = (p: PatchFile = patch, d: DailyFile = daily): LoadedSnapshot => ({
  patch: p,
  daily: d,
  freshness: {
    league: d.league,
    published_at: "2026-11-23T05:10:00Z",
    game_patch: p.game_patch,
    crawl_date: d.crawl_date,
    characters_used: d.freshness.characters_used,
    age_days: 2,
    checked_at: "2026-11-25T12:00:00Z",
    source: "network",
  },
});
const snapshot = snapshotOf();
const game = (dir: string) => read(`golden/${dir}/game.txt`);

afterEach(() => {
  cleanup();
  setSnapshot(null);
});

function show(text: string, snap: LoadedSnapshot | null = snapshot) {
  return render(CheckResult, { check: evaluateItem(text, snap) });
}
const stateOf = () => (document.querySelector("[data-state]") as HTMLElement).dataset.state;
const word = () => screen.getByTestId("verdict-word").textContent;
const rowOf = (text: string) => screen.getByText(text, { exact: false }).closest("li") as HTMLElement;

describe("verdict states", () => {
  it("KEEP: counted mods are highlighted with roll tier and demand tier, the rest greyed", () => {
    show(game("001-ring-keep-life-attack"));
    expect(word()).toBe("KEEP");
    const life = rowOf("to maximum Life");
    expect(life.dataset.counted).toBe("true");
    expect(life.textContent).toContain("T1");
    expect(within(life).getByText("S")).toBeTruthy();
    const fire = rowOf("to Fire Resistance");
    expect(fire.dataset.counted).toBe("true");
    const lightning = rowOf("to Lightning Resistance");
    expect(lightning.dataset.counted).toBe("false");
    expect(lightning.textContent).toContain("T5");
    expect(rowOf("Global Critical Strike Chance").textContent).toContain("implicit");
    // roll range annotations are not shown
    expect(screen.queryByText(/\(100-114\)/)).toBeNull();
  });

  it("PRICE CHECK with a low-data marker", () => {
    show(game("009-amulet-low-data-cap"));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/Low data \(n=150\) · verdict capped/)).toBeTruthy();
  });

  it("PRICE CHECK, partial fit with a corrupted note", () => {
    show(game("005-body-corrupted-partial"));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/Corrupted: the open prefix and the 2 open suffixes can't be crafted, so they don't count/)).toBeTruthy();
    expect(screen.getAllByText("Corrupted").length).toBeGreaterThan(0); // in the item line
    // open slots are shown as placeholder rows, like the mock-up
    expect(screen.getAllByText("Open prefix")).toHaveLength(1);
    expect(screen.getAllByText("Open suffix")).toHaveLength(2);
  });

  it("PRICE CHECK from a fractured mod (no buyer named)", () => {
    show(game("006-gloves-fractured-core"));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/fractured mod builds want/)).toBeTruthy();
    expect(rowOf("to maximum Life").textContent).toContain("fractured");
  });

  it("NO BUYER", () => {
    show(game("004-boots-no-buyer"));
    expect(word()).toBe("NO BUYER");
    expect(screen.getByText(/No ladder buyer found/)).toBeTruthy();
    for (const li of document.querySelectorAll("li[data-counted]")) expect((li as HTMLElement).dataset.counted).toBe("false");
  });

  it("NOT SCORED unique with its price", () => {
    show(game("007-unique-ring-not-scored"));
    expect(word()).toBe("NOT SCORED");
    expect(screen.getByTestId("price").textContent).toContain("3 chaos");
    expect(screen.queryByRole("button", { name: "Why?" })).toBeNull();
  });

  it("NOT SCORED unique that is not in the price list", () => {
    show(game("007-unique-ring-not-scored").replace("Ventor's Gamble", "Mystery Ring"));
    expect(screen.getByTestId("price").textContent).toContain("No price listed");
  });

  it("NOT SCORED, unsupported item (class not scored in the patch)", () => {
    const p = clone(patch);
    p.item_classes.Ring.scored = false;
    show(game("001-ring-keep-life-attack"), snapshotOf(p));
    expect(word()).toBe("NOT SCORED");
    expect(screen.getByText(/can't score this kind of item yet/)).toBeTruthy();
  });

  it("flags unrecognised mod lines and still scores the rest", () => {
    show(game("001-ring-keep-life-attack").replace("to Fire Resistance", "to Frobnication"));
    expect(screen.getByTestId("unrecognised").textContent).toContain("Frobnication");
    expect(screen.getByText(/Some mod lines weren't recognised/)).toBeTruthy();
    expect(["KEEP", "PRICE CHECK"]).toContain(word());
  });

  it("capped when the data is not validated", () => {
    const d = clone(daily);
    d.validated = false;
    show(game("001-ring-keep-life-attack"), snapshotOf(patch, d));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/hasn't been validated yet/)).toBeTruthy();
  });

  it("validated data but no validated thresholds for this class: says so per class", () => {
    const d = clone(daily);
    d.validated = true;
    d.params.thresholds.default.keep_fit = null as never;
    show(game("001-ring-keep-life-attack"), snapshotOf(patch, d));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/Not validated for this item class yet/)).toBeTruthy();
    expect(screen.queryByText(/hasn't been validated yet/)).toBeNull();
  });
});

describe("main panel and review fixes", () => {
  const buildLabels = daily.build_nodes.map((n) => n.label);
  const mainText = () => (document.querySelector("section[aria-label='Item verdict']") as HTMLElement).textContent ?? "";

  it("never names a build outside the Why? section, for every verdict", () => {
    for (const dir of [
      "001-ring-keep-life-attack",
      "003-jewel-partial-life-attack",
      "004-boots-no-buyer",
      "005-body-corrupted-partial",
      "006-gloves-fractured-core",
      "009-amulet-low-data-cap",
    ]) {
      cleanup();
      show(game(dir));
      for (const label of buildLabels) expect(mainText(), dir).not.toContain(label);
    }
  });

  it("niche-build PRICE CHECK", () => {
    const d = clone(daily);
    d.params.thresholds.default.min_build_accounts = 2000;
    show(game("001-ring-keep-life-attack"), snapshotOf(patch, d));
    expect(word()).toBe("PRICE CHECK");
    expect(screen.getByText(/Fits a small build/)).toBeTruthy();
  });

  it("the unique price is shown once", () => {
    show(game("007-unique-ring-not-scored"));
    expect(mainText().match(/3 chaos/g)).toHaveLength(1);
  });

  it("highlights by the per-mod tier gate, not by shared stat", () => {
    // Two life mods: only the one that passes the gate is highlighted.
    const text = game("001-ring-keep-life-attack");
    show(text);
    expect(rowOf("to Lightning Resistance").dataset.counted).toBe("false"); // T5, fails the gate, stat is core
  });

  it("marks a fractured core mod as the reason (golden 006)", () => {
    show(game("006-gloves-fractured-core"));
    const life = rowOf("to maximum Life");
    expect(life.dataset.reason).toBe("fractured");
    expect(life.textContent).toContain("fractured core mod");
    expect(life.querySelector(".tag")).toBeNull(); // the plain "fractured" tag is hidden next to the badge
    expect(rowOf("to maximum Mana").dataset.reason).toBeUndefined();
  });

  it("counted rows carry visually hidden text, and the result is one polite live region", () => {
    show(game("001-ring-keep-life-attack"));
    expect(rowOf("to maximum Life").textContent).toContain("Wanted by this build");
    expect(rowOf("to Lightning Resistance").textContent).not.toContain("Wanted by this build");
    const live = document.querySelectorAll("[aria-live]");
    expect(live).toHaveLength(1);
    expect(live[0].getAttribute("aria-live")).toBe("polite");
    expect(document.querySelector("[role=alert]")).toBeNull();
  });

  it("the Why? button controls the Why panel", async () => {
    show(game("001-ring-keep-life-attack"));
    const btn = screen.getByRole("button", { name: "Why?" });
    expect(btn.getAttribute("aria-controls")).toBe("why-panel");
    expect(document.getElementById("why-panel")).not.toBeNull();
    await fireEvent.click(btn);
    expect(btn.getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById("why-panel")!.querySelector("[data-testid=why]")).not.toBeNull();
  });

  it("Why?: item name, best build first with its bar, mods the build does not want, characters used", async () => {
    show(game("001-ring-keep-life-attack"));
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    const why = screen.getByTestId("why");
    expect(why.textContent).toMatch(/Gale Coil · best fit: /);
    expect(why.querySelector(".bar span.best")).not.toBeNull();
    expect(why.textContent).toContain("not wanted by this build"); // Lightning Resistance (T5) and the implicit are not core picks
    expect(screen.getByTestId("freshness").textContent).toMatch(/\d[\d,]* characters/);
  });

  it("unsupported items (currency, gem, flask, map) show the NOT SCORED panel with the item name", () => {
    const titles = ["Divine Orb", "Fireball", "Quicksilver Flask of Heat", "Dunes Map"];
    for (const text of [
      "Item Class: Stackable Currency\nRarity: Currency\nDivine Orb\n--------\nStack Size: 1/10",
      "Item Class: Skill Gems\nRarity: Gem\nFireball\n--------\nLevel: 20",
      "Item Class: Utility Flasks\nRarity: Magic\nQuicksilver Flask of Heat\n--------\nItem Level: 80",
      "Item Class: Maps\nRarity: Normal\nDunes Map\n--------\nItem Level: 80",
    ]) {
      cleanup();
      show(text);
      expect(word()).toBe("NOT SCORED");
      expect(stateOf()).toBe("unsupported_item");
      expect(screen.getByText("ELO can't score this kind of item yet.")).toBeTruthy();
      expect(screen.getByTestId("unsupported-title").textContent).toBe(titles.shift());
    }
  });

  it("a partial fit does not say the verdict is capped", () => {
    show(game("003-jewel-partial-life-attack"));
    expect(mainText()).not.toContain("verdict capped");
  });
});

describe("messages", () => {
  it("unidentified", () => {
    show(game("001-ring-keep-life-attack").replace("--------\nItem Level", "--------\nUnidentified\n--------\nItem Level"));
    expect(stateOf()).toBe("unidentified");
    expect(screen.getByText(/Identify this item first/)).toBeTruthy();
  });

  it("unsupported language", () => {
    show(game("008-french-client-unsupported"));
    expect(stateOf()).toBe("unsupported_language");
    expect(screen.getByText(/ELO currently supports the English client/)).toBeTruthy();
  });

  it("not an item", () => {
    show("hello world");
    expect(stateOf()).toBe("not_an_item");
  });

  it("no data yet", () => {
    show(game("001-ring-keep-life-attack"), null);
    expect(document.querySelector("[data-state=no_data]")!.textContent).toContain("No data yet");
  });

  it("empty text shows nothing", () => {
    const { container } = show("   ");
    expect(container.textContent?.trim()).toBe("");
  });
});

describe("Why? panel", () => {
  it("shows best build, size, fit, other builds and freshness", async () => {
    show(game("001-ring-keep-life-attack"));
    expect(screen.queryByTestId("why")).toBeNull();
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    const why = screen.getByTestId("why");
    expect(why.textContent).toContain("Why KEEP");
    expect(why.textContent).toMatch(/This build: n = 1800 · fit 61%/);
    expect(why.textContent).toContain("Core mods on this item");
    expect(why.textContent).toMatch(/On \d+% of this build's items/);
    expect(why.textContent).toContain("Other builds that fit");
    expect(screen.getByTestId("freshness").textContent).toContain("Covens · ladder data from 2 days ago (2026-11-23)");
  });

  it("NO BUYER explains that no build is named", async () => {
    show(game("004-boots-no-buyer"));
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    expect(screen.getByTestId("why").textContent).toContain("No build is named.");
  });
});

function fakeActions() {
  const calls = { open: [] as string[], wrong: [] as Record<string, unknown>[], debug: [] as string[] };
  const actions: CheckActions = {
    openUrl: async (u) => void calls.open.push(u),
    logVerdictWrong: async (e) => void calls.wrong.push(e),
    copyDebugInfo: async (t) => void calls.debug.push(t),
    appVersion: async () => "9.9.9",
  };
  return { actions, calls };
}

describe("Why? panel: raw numbers, links, feedback buttons, trade search", () => {
  it("shows share, demand and the cautious demand per counted mod", async () => {
    show(game("001-ring-keep-life-attack"));
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    const numbers = screen.getAllByTestId("mod-numbers");
    expect(numbers.length).toBeGreaterThan(0);
    for (const n of numbers) expect(n.textContent).toMatch(/On \d+% of this build's items · demand \d\.\d{3} \(cautious \d\.\d{3}\)/);
  });

  it("lists at most three other builds", async () => {
    show(game("001-ring-keep-life-attack"));
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    const view = (evaluateItem(game("001-ring-keep-life-attack"), snapshot) as { view: { why: { builds: unknown[] } } }).view;
    expect(view.why.builds.length).toBeLessThanOrEqual(4); // best + 3
  });

  it("Open trade search is always visible and opens the prepared URL through the opener", async () => {
    const { actions, calls } = fakeActions();
    render(CheckResult, { check: evaluateItem(game("001-ring-keep-life-attack"), snapshot), actions });
    await fireEvent.click(screen.getByTestId("open-trade"));
    expect(calls.open).toHaveLength(1);
    expect(calls.open[0]).toContain("https://www.pathofexile.com/trade/search/Covens?q=");
    expect(calls.open[0]).toContain(encodeURIComponent("accessory.ring"));
    await vi.waitFor(() => expect(screen.getByTestId("feedback").textContent).toContain("Trade search opened"));
  });

  it("Open trade search is also there for NO BUYER, and a failure is shown", async () => {
    const actions: CheckActions = { ...fakeActions().actions, openUrl: async () => Promise.reject(new Error("blocked")) };
    render(CheckResult, { check: evaluateItem(game("004-boots-no-buyer"), snapshot), actions });
    await fireEvent.click(screen.getByTestId("open-trade"));
    await vi.waitFor(() => expect(screen.getByTestId("feedback").textContent).toContain("didn't work"));
  });

  it("wiki and poedb links open the base's pages", async () => {
    const { actions, calls } = fakeActions();
    render(CheckResult, { check: evaluateItem(game("001-ring-keep-life-attack"), snapshot), actions });
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    await fireEvent.click(screen.getByRole("button", { name: "Wiki" }));
    await fireEvent.click(screen.getByRole("button", { name: "poedb" }));
    expect(calls.open[0]).toMatch(/^https:\/\/www\.poewiki\.net\/wiki\/[A-Za-z_%0-9']+$/);
    expect(calls.open[1]).toMatch(/^https:\/\/poedb\.tw\/us\//);
  });

  it("Verdict wrong logs the item, the verdict and the snapshot", async () => {
    const { actions, calls } = fakeActions();
    render(CheckResult, { check: evaluateItem(game("001-ring-keep-life-attack"), snapshot), actions });
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    await fireEvent.click(screen.getByTestId("verdict-wrong"));
    await vi.waitFor(() => expect(calls.wrong).toHaveLength(1));
    const e = calls.wrong[0];
    expect(e.verdict).toBe("KEEP");
    expect(e.app_version).toBe("9.9.9");
    expect(e.item_text).toBe(game("001-ring-keep-life-attack"));
    expect(e.snapshot).toMatchObject({ league: "Covens", crawl_date: daily.crawl_date });
  });

  it("Copy debug info hands Rust the item text, app version and snapshot date", async () => {
    const { actions, calls } = fakeActions();
    render(CheckResult, { check: evaluateItem(game("001-ring-keep-life-attack"), snapshot), actions });
    await fireEvent.click(screen.getByRole("button", { name: "Why?" }));
    await fireEvent.click(screen.getByTestId("copy-debug"));
    await vi.waitFor(() => expect(calls.debug).toHaveLength(1));
    expect(calls.debug[0]).toContain("App version: 9.9.9");
    expect(calls.debug[0]).toContain(`ladder data ${daily.crawl_date}`);
    expect(calls.debug[0]).toContain("Verdict: KEEP");
    expect(calls.debug[0]).toContain(game("001-ring-keep-life-attack").trim());
  });
});

describe("Check an item screen", () => {
  it("shows 'No data yet' until a snapshot is set, then scores pasted text", async () => {
    render(CheckItem);
    const box = screen.getByLabelText("Item text");
    await fireEvent.input(box, { target: { value: game("001-ring-keep-life-attack") } });
    expect(document.querySelector("[data-state=no_data]")!.textContent).toContain("No data yet");

    snapshotSource.set(snapshot);
    await Promise.resolve();
    expect(await screen.findByTestId("verdict-word")).toBeTruthy();
    expect(word()).toBe("KEEP");

    await fireEvent.click(screen.getByRole("button", { name: "Clear" }));
    expect(screen.queryByTestId("verdict-word")).toBeNull();
  });

  it("accepts CRLF text from the Windows clipboard", async () => {
    snapshotSource.set(snapshot);
    render(CheckItem);
    await fireEvent.input(screen.getByLabelText("Item text"), {
      target: { value: game("004-boots-no-buyer").replace(/\n/g, "\r\n") },
    });
    expect(word()).toBe("NO BUYER");
  });

  it("development-only button loads the fixture snapshot", async () => {
    render(CheckItem);
    await fireEvent.click(screen.getByRole("button", { name: /Load test data/ }));
    await fireEvent.input(screen.getByLabelText("Item text"), { target: { value: game("001-ring-keep-life-attack") } });
    expect(await screen.findByTestId("verdict-word")).toBeTruthy();
    expect(word()).toBe("KEEP");
  });
});
