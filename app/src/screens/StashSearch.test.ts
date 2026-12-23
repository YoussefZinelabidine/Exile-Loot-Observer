// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/svelte";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { LoadedSnapshot } from "../lib/snapshot/loader";
import { setSnapshot } from "../lib/snapshot/source";
import type { DailyFile, PatchFile } from "../lib/snapshot/types";
import type { StashActions } from "../lib/stash-search/actions";
import { MemoryPrefs } from "../lib/stash-search/saved";
import { createStashService } from "../lib/stash-search/service";
import { snapshotSource } from "../lib/snapshot/source";
import StashSearch from "./StashSearch.svelte";

vi.mock("@tauri-apps/plugin-opener", () => ({ openUrl: vi.fn(async () => {}) }));

const dir = resolve(process.cwd(), "../shared/fixtures/snapshot") + "/";
const patch: PatchFile = JSON.parse(readFileSync(dir + "patch.json", "utf8"));
const daily: DailyFile = JSON.parse(readFileSync(dir + "daily.json", "utf8"));
const snapshot = (p = patch): LoadedSnapshot => ({
  patch: p,
  daily,
  freshness: { league: daily.league, published_at: "x", game_patch: p.game_patch, crawl_date: daily.crawl_date, age_days: 0, checked_at: "x", source: "cache" },
});

function fakes() {
  const calls = { copy: [] as string[], apply: [] as string[], publish: [] as unknown[][] };
  const actions: StashActions = {
    copy: async (t) => void calls.copy.push(t),
    publish: async (items, overlay, hotkeys) => void calls.publish.push([items, overlay, hotkeys]),
  };
  const storage = new MemoryPrefs();
  const service = createStashService({ storage, actions, snapshot: snapshotSource });
  void service.start();
  stoppers.push(() => service.stop());
  return { calls, actions, storage, service };
}
const stoppers: (() => void)[] = [];
const str = () => (screen.getByTestId("search-string") as HTMLTextAreaElement).value;

afterEach(() => {
  cleanup();
  for (const stop of stoppers.splice(0)) stop();
  setSnapshot(null);
});

describe("Stash search screen", () => {
  it("says so without data", () => {
    const f = fakes();
    render(StashSearch, f);
    expect(screen.getByTestId("no-data")).toBeTruthy();
  });

  it("ticks the top three core mods, shows the live counter and copies through Rust", async () => {
    setSnapshot(snapshot());
    const f = fakes();
    render(StashSearch, f);
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    expect(screen.getAllByRole("checkbox", { checked: true }).filter((c) => c.getAttribute("aria-label"))).toHaveLength(3);
    const counter = screen.getByTestId("counter");
    expect(counter.textContent).toContain(`${str().length} / 250`);
    expect(counter.dataset.status).toBe("ok");
    await fireEvent.click(screen.getByTestId("copy"));
    await waitFor(() => expect(f.calls.copy).toEqual([str()]));
    expect(screen.queryByTestId("apply")).toBeNull();
  });

  it("unticking a mod shortens the string; match modes change its shape", async () => {
    setSnapshot(snapshot());
    render(StashSearch, fakes());
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    const before = str();
    expect(before.match(/"/g)).toHaveLength(2);
    await fireEvent.click(screen.getByRole("radio", { name: "All of these" }));
    expect(str().match(/"/g)).toHaveLength(6);
    await fireEvent.click(screen.getByRole("radio", { name: "At least 2 of these" }));
    expect(str()).not.toContain("(?=");
    expect(str().match(/"/g)).toHaveLength(6);
    const first = screen.getAllByRole("checkbox").find((c) => c.getAttribute("aria-label") && (c as HTMLInputElement).checked)!;
    await fireEvent.click(first);
    expect(screen.getAllByRole("checkbox", { checked: true }).filter((c) => c.getAttribute("aria-label"))).toHaveLength(2);
  });

  it("over 250: red counter, copy blocked, both fixes offered; split gives two copyable strings", async () => {
    const p: PatchFile = JSON.parse(JSON.stringify(patch));
    for (const f of p.search_fragments["Ring"]) f.regex = "x".repeat(22) + f.regex;
    setSnapshot(snapshot(p));
    const f = fakes();
    render(StashSearch, f);
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    await fireEvent.click(screen.getByTestId("show-all"));
    for (const box of screen.getAllByRole("checkbox").filter((c) => c.getAttribute("aria-label") && !(c as HTMLInputElement).checked).slice(0, 4)) {
      await fireEvent.click(box);
    }
    expect(screen.getByTestId("counter").dataset.status).toBe("over");
    expect((screen.getByTestId("copy") as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByTestId("loosen")).toBeTruthy();
    await fireEvent.click(screen.getByTestId("split"));
    const parts = screen.getAllByTestId("split-part");
    expect(parts).toHaveLength(2);
    for (const part of parts) {
      const text = (part.querySelector("textarea") as HTMLTextAreaElement).value;
      expect(text.length).toBeLessThanOrEqual(250);
    }
    await fireEvent.click(screen.getByRole("button", { name: "Copy search 1" }));
    await waitFor(() => expect(f.calls.copy).toHaveLength(1));
  });

  it("saves up to five; a sixth asks which one to replace; everything is published to Rust", async () => {
    setSnapshot(snapshot());
    const f = fakes();
    render(StashSearch, f);
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    for (let i = 1; i <= 5; i++) {
      await fireEvent.input(screen.getByLabelText("Name for the saved search"), { target: { value: `Search ${i}` } });
      await fireEvent.click(screen.getByTestId("save"));
    }
    await waitFor(() => expect(screen.getByTestId("saved-list").querySelectorAll("li")).toHaveLength(5));
    await fireEvent.input(screen.getByLabelText("Name for the saved search"), { target: { value: "Sixth" } });
    await fireEvent.click(screen.getByTestId("save"));
    expect(screen.getByTestId("replace")).toBeTruthy();
    await fireEvent.click(screen.getByTestId("replace").querySelectorAll("button")[2]);
    await waitFor(() => expect(screen.getByTestId("saved-list").textContent).toContain("Sixth"));
    expect(screen.getByTestId("saved-list").querySelectorAll("li")).toHaveLength(5);
    expect((await f.storage.load()).searches.map((s) => s.name)).toEqual(["Search 1", "Search 2", "Sixth", "Search 4", "Search 5"]);
    await waitFor(() => expect(f.calls.publish.length).toBeGreaterThan(0));
    const last = f.calls.publish.at(-1)!;
    expect((last[0] as { name: string; search: string }[]).map((x) => x.name)).toContain("Sixth");
    expect((last[0] as { search: string }[]).every((x) => x.search.length > 0)).toBe(true);
    expect(last.slice(1)).toEqual([false, false]);
  });

  it("the two in-game settings are off by default and are published when turned on", async () => {
    setSnapshot(snapshot());
    const f = fakes();
    render(StashSearch, f);
    await waitFor(() => expect(f.calls.publish.length).toBeGreaterThan(0));
    expect((screen.getByTestId("overlay-list") as HTMLInputElement).checked).toBe(false);
    expect((screen.getByTestId("search-hotkeys") as HTMLInputElement).checked).toBe(false);
    await fireEvent.click(screen.getByTestId("search-hotkeys"));
    await waitFor(() => expect(f.calls.publish.at(-1)!.at(2)).toBe(true));
    expect((await f.storage.load()).hotkeys).toBe(true);
  });

  it("a saved search is rebuilt after a patch and says so", async () => {
    setSnapshot(snapshot());
    const f = fakes();
    const first = render(StashSearch, f);
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    await fireEvent.input(screen.getByLabelText("Name for the saved search"), { target: { value: "Mine" } });
    await fireEvent.click(screen.getByTestId("save"));
    await waitFor(() => expect(f.storage.value.searches).toHaveLength(1));
    first.unmount();
    const p: PatchFile = JSON.parse(JSON.stringify(patch));
    p.game_patch = "9.9.9";
    for (const fr of p.search_fragments["Ring"]) fr.regex += "z";
    setSnapshot(snapshot(p));
    render(StashSearch, f);
    expect((await screen.findByTestId("updated-note")).textContent).toContain("9.9.9");
    expect(screen.queryByRole("button", { name: /apply/i })).toBeNull();
    // copying acknowledges it
    await fireEvent.click(within(screen.getByTestId("saved-list")).getByRole("button", { name: "Copy" }));
    await waitFor(() => expect(screen.queryByTestId("updated-note")).toBeNull());
  });

  it("opening a saved search restores its ticks", async () => {
    setSnapshot(snapshot());
    const f = fakes();
    render(StashSearch, f);
    await waitFor(() => expect(str().length).toBeGreaterThan(0));
    const original = str();
    await fireEvent.input(screen.getByLabelText("Name for the saved search"), { target: { value: "Keep" } });
    await fireEvent.click(screen.getByTestId("save"));
    await fireEvent.click(screen.getByRole("radio", { name: "All of these" }));
    expect(str()).not.toBe(original);
    await fireEvent.click(await screen.findByRole("button", { name: "Open" }));
    expect(str()).toBe(original);
  });
});
