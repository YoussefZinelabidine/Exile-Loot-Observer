// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/svelte";
import { afterEach, describe, expect, it, vi } from "vitest";

const calls: string[] = [];
vi.mock("@tauri-apps/plugin-updater", () => ({
  check: async () => ({ version: "0.2.0", downloadAndInstall: async () => void calls.push("install") }),
}));
vi.mock("@tauri-apps/plugin-process", () => ({ relaunch: async () => void calls.push("relaunch") }));
vi.mock("@tauri-apps/api/core", () => ({ invoke: async () => undefined }));

import App from "../../App.svelte";
import { DEFAULT_SETTINGS, settingsLoaded, settingsStore } from "../settings";
import { updater } from "./index";

afterEach(cleanup);

describe("update card", () => {
  it("shows in the side menu only when an update exists, and installs only on the click", async () => {
    settingsStore.set({ ...DEFAULT_SETTINGS, firstRunDone: true });
    settingsLoaded.set(true);
    render(App);
    expect(screen.queryByTestId("update-card")).toBeNull();
    await updater().checkNow();
    const card = await screen.findByTestId("update-card");
    expect(card.textContent).toContain("Update available — v0.2.0");
    expect(calls).toEqual([]);
    await fireEvent.click(screen.getByRole("button", { name: "Install and restart" }));
    await waitFor(() => expect(calls).toEqual(["install", "relaunch"]));
  });
});
