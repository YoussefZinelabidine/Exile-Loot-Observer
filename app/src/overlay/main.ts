import { mount } from "svelte";
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/space-grotesk/500.css";
import "@fontsource/space-grotesk/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "../styles/theme.css";
import { listen } from "@tauri-apps/api/event";
import { createOverlayController } from "../lib/overlay/controller";
import { createTauriBridge } from "../lib/overlay/tauri-bridge";
import { createSnapshotLoader, type LoadedSnapshot } from "../lib/snapshot/loader";
import { setSnapshot } from "../lib/snapshot/source";
import { SNAPSHOT_UPDATED_EVENT } from "../lib/snapshot/start";
import { TauriStorage, tauriFetchBytes } from "../lib/snapshot/tauri";
import Overlay from "./Overlay.svelte";

// The overlay runs in its own webview. It never downloads: it reads the copy the main window keeps in the cache
// folder, at start, whenever the main window says it changed (event), and every 30 minutes as a safety net.
let snapshot: LoadedSnapshot | null = null;
const loader = createSnapshotLoader({
  baseUrl: "",
  fetchBytes: tauriFetchBytes,
  storage: new TauriStorage(),
  appVersion: "0.0.0",
});
async function reload() {
  snapshot = await loader.loadCached();
  setSnapshot(snapshot);
}
void reload();
setInterval(() => void reload(), 30 * 60 * 1000);
void listen(SNAPSHOT_UPDATED_EVENT, () => void reload()).catch(() => {
  // not running inside the Tauri app
});

const bridge = createTauriBridge();
const controller = createOverlayController({ bridge, getSnapshot: () => snapshot });
controller.start();

export default mount(Overlay, {
  target: document.getElementById("overlay")!,
  props: { controller, setPanelRect: (rect, seq) => bridge.setPanelRect(rect, seq) },
});
