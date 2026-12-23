import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

// One version for the app: tauri.conf.json, Cargo.toml and package.json must say the same (docs/release.md).
const read = (p: string) => readFileSync(resolve(process.cwd(), p), "utf8");

describe("app version", () => {
  const pkg = JSON.parse(read("package.json")).version as string;
  const conf = JSON.parse(read("src-tauri/tauri.conf.json")).version as string;
  const cargo = /^version\s*=\s*"([^"]+)"/m.exec(read("src-tauri/Cargo.toml"))?.[1];

  it("is the same in package.json, tauri.conf.json and Cargo.toml", () => {
    expect(pkg).toMatch(/^\d+\.\d+\.\d+$/);
    expect(conf).toBe(pkg);
    expect(cargo).toBe(pkg);
  });

  it("the updater is configured: signed artifacts, per-user NSIS, public key and endpoint", () => {
    const c = JSON.parse(read("src-tauri/tauri.conf.json"));
    expect(c.bundle.createUpdaterArtifacts).toBe(true);
    expect(c.bundle.targets).toEqual(["nsis"]);
    expect(c.bundle.windows.nsis.installMode).toBe("currentUser");
    expect(c.plugins.updater.pubkey.length).toBeGreaterThan(50);
    expect(c.plugins.updater.endpoints).toEqual([
      "https://github.com/YoussefZinelabidine/Exile-Loot-Observer/releases/latest/download/latest.json",
    ]);
  });

  it("only the main window may use the updater and the relaunch", () => {
    const main = JSON.parse(read("src-tauri/capabilities/default.json"));
    const overlay = JSON.parse(read("src-tauri/capabilities/overlay.json"));
    expect(main.permissions).toContain("updater:allow-download-and-install");
    expect(main.permissions).toContain("process:allow-restart");
    const text = JSON.stringify(overlay.permissions);
    expect(text).not.toMatch(/updater|process:/);
  });
});
