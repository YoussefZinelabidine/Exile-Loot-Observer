import { mount } from "svelte";
import "@fontsource/inter/400.css";
import "@fontsource/inter/500.css";
import "@fontsource/inter/600.css";
import "@fontsource/space-grotesk/500.css";
import "@fontsource/space-grotesk/700.css";
import "@fontsource/jetbrains-mono/400.css";
import "./styles/theme.css";
import App from "./App.svelte";
import { startSnapshotService } from "./lib/snapshot/start";

const app = mount(App, { target: document.getElementById("app")! });

// Check for new game data now and every 3 hours (does nothing without a configured data source).
void startSnapshotService();

export default app;