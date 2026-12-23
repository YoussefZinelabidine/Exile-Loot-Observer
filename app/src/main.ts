import { mount } from "svelte";
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/space-grotesk/500.css";
import "@fontsource/space-grotesk/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "./styles/theme.css";
import App from "./App.svelte";
import { startHotkeyStatus } from "./lib/hotkeys/status";
import { loadSettings } from "./lib/settings";
import { updater } from "./lib/update";
import { startSnapshotService } from "./lib/snapshot/start";
import { stashService } from "./lib/stash-search/service";

const app = mount(App, { target: document.getElementById("app")! });

// Check for new game data now and every 3 hours (does nothing without a configured data source).
void startSnapshotService();
// Tell the player when another program holds ELO's hotkeys (banner + Data and settings).
void startHotkeyStatus();
// The player's settings (from Rust) and the saved stash searches (Rust needs them for the overlay list and Ctrl+1..5).
void loadSettings();
// App updates: first check after 30 s, then every 6 h; the player decides when to install (main window only).
updater().start();
void stashService().start();

export default app;