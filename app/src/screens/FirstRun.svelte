<script lang="ts">
  import { bindingLabel, settingsStore } from "../lib/settings";
  import { GGG_DISCLAIMER } from "../lib/settings/data-status";

  let { done }: { done: () => void | Promise<void> } = $props();
</script>

<main class="first-run" data-testid="first-run" aria-labelledby="welcome">
  <div class="card">
    <h1 id="welcome">Welcome to ELO</h1>
    <p>
      ELO tells you, while you play, whether a dropped rare item is worth keeping. It compares the item's mods with what
      players on the ladder actually wear and shows KEEP, PRICE CHECK or NO BUYER. It also builds stash search strings for
      the mods your build wants.
    </p>
    <h2>In game</h2>
    <ul>
      <li>
        Point at an item and press <kbd>{bindingLabel($settingsStore.quick)}</kbd> for a quick verdict next to the cursor.
      </li>
      <li>
        Press <kbd>{bindingLabel($settingsStore.panel)}</kbd> for the full panel with the mods and the reasons.
      </li>
      <li>You can change both keys in Data and settings.</li>
    </ul>
    <h2>Before you start</h2>
    <ul>
      <li>Run Path of Exile in <strong>windowed fullscreen</strong>. ELO's overlay can't show over exclusive fullscreen.</li>
      <li>ELO reads <strong>English</strong> item text only: set the game language to English.</li>
      <li>
        If Awakened PoE Trade is running, it also uses Ctrl+D. Only one program can have a key: close it, or change ELO's
        hotkeys in Data and settings. ELO tells you when a key is taken.
      </li>
    </ul>
    <p class="muted" data-testid="first-run-disclaimer">{GGG_DISCLAIMER}</p>
    <button type="button" class="start" data-testid="get-started" onclick={() => void done()}>Get started</button>
  </div>
</main>

<style>
  .first-run {
    display: flex;
    justify-content: center;
    padding: 48px 24px;
    height: 100vh;
    overflow: auto;
    box-sizing: border-box;
  }
  .card {
    max-width: 640px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 28px 32px;
    color: var(--text-2);
    display: flex;
    flex-direction: column;
    gap: 12px;
    align-self: flex-start;
  }
  h1 {
    margin: 0;
  }
  h2 {
    margin: 8px 0 0;
    font-size: 15px;
    color: var(--text);
  }
  p,
  ul {
    margin: 0;
  }
  ul {
    padding-left: 20px;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  kbd {
    font-family: var(--font-mono);
    background: var(--surface-input);
    border: 1px solid var(--border-strong);
    border-radius: 4px;
    padding: 1px 6px;
    color: var(--text);
  }
  .muted {
    color: var(--text-muted);
    font-size: 13px;
  }
  .start {
    align-self: flex-start;
    font: inherit;
    font-weight: 600;
    color: var(--bg);
    background: var(--accent);
    border: none;
    border-radius: var(--radius-control);
    padding: 10px 20px;
    cursor: pointer;
  }
</style>
