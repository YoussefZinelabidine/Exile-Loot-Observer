<script lang="ts">
  import { openUrl } from "@tauri-apps/plugin-opener";
  import KeyCapture from "../lib/settings/KeyCapture.svelte";
  import { checkedLine, dataRows, GGG_DISCLAIMER, verdictStatus } from "../lib/settings/data-status";
  import { hotkeyStatus, settingsLines } from "../lib/hotkeys/status";
  import { bindingLabel, DEFAULT_SETTINGS, settingsStore, updateSettings, type Binding, type Settings } from "../lib/settings";
  import { snapshotSource, snapshotStatus } from "../lib/snapshot/source";
  import { checkSnapshotNow } from "../lib/snapshot/start";
  import { updater, updateLine } from "../lib/update";
  import { stashService, type StashService } from "../lib/stash-search";

  let { service = stashService() }: { service?: StashService } = $props();
  // svelte-ignore state_referenced_locally
  const stash = service.prefs;
  // svelte-ignore state_referenced_locally
  const stashError = service.error;

  const updates = updater();
  const updateState = updates.state;
  let message = $state("");
  let checking = $state(false);
  let now = $state(new Date());
  $effect(() => {
    const t = setInterval(() => (now = new Date()), 30_000);
    return () => clearInterval(t);
  });

  const rows = $derived(dataRows($snapshotSource));
  const verdicts = $derived(verdictStatus($snapshotSource));
  const hotkeys = $derived(settingsLines($hotkeyStatus, { quick: bindingLabel($settingsStore.quick), panel: bindingLabel($settingsStore.panel) }));

  /** Saves a change; returns the reason it was refused, or null. */
  async function change(patch: Partial<Settings>): Promise<string | null> {
    const r = await updateSettings(patch, { searchHotkeys: $stash.hotkeys });
    message = r.ok ? "Saved." : r.error;
    if (r.ok && (patch.quick || patch.panel)) {
      // The old key's result no longer applies; the new one is reported when the game is in front.
      hotkeyStatus.update((l) => l.filter((s) => !((patch.quick && s.key === "quick") || (patch.panel && s.key === "panel"))));
    }
    return r.ok ? null : r.error;
  }

  async function checkNow() {
    checking = true;
    try {
      await checkSnapshotNow();
    } finally {
      checking = false;
    }
  }

  const link = (url: string) => void openUrl(url).catch(() => (message = "Couldn't open the browser."));
</script>

<h1>Data and settings</h1>

<section class="panel" aria-label="Game data">
  <h2>Game data</h2>
  {#if $snapshotSource}
    <dl class="rows" data-testid="data-rows">
      {#each rows as r (r.label)}
        <dt>{r.label}</dt>
        <dd>{r.value}</dd>
      {/each}
    </dl>
  {:else}
    <p data-testid="data-freshness">No data yet.</p>
  {/if}
  <p class="muted" data-testid="data-status">
    {#if $snapshotStatus.status === "no_data_source"}No data source configured.{:else}{$snapshotStatus.message}{/if}
    {checkedLine($snapshotStatus.checkedAt, now)}
  </p>
  <div class="actions">
    <button type="button" data-testid="check-now" disabled={checking} onclick={() => void checkNow()}>
      {checking ? "Checking…" : "Check now"}
    </button>
  </div>
</section>

<section class="panel" aria-label="App updates">
  <h2>App updates</h2>
  <p data-testid="update-line">{updateLine($updateState)}</p>
  <div class="actions">
    <button type="button" data-testid="update-check" disabled={$updateState.kind === "checking" || $updateState.kind === "installing"} onclick={() => void updates.checkNow()}>
      Check for updates
    </button>
    {#if $updateState.kind === "available"}
      <button type="button" data-testid="update-install" onclick={() => void updates.install()}>Install and restart</button>
    {/if}
  </div>
</section>

<section class="panel" aria-label="Verdicts">
  <h2>Verdicts</h2>
  <p data-testid="verdict-status" data-validated={verdicts.validated}>{verdicts.text}</p>
</section>

<section class="panel" aria-label="Hotkeys">
  <h2>Hotkeys</h2>
  <KeyCapture label="Quick check" value={$settingsStore.quick} onchange={(b: Binding) => change({ quick: b })} />
  <KeyCapture label="Panel" value={$settingsStore.panel} onchange={(b: Binding) => change({ panel: b })} />
  <div class="actions">
    <button
      type="button"
      data-testid="reset-hotkeys"
      onclick={() => void change({ quick: DEFAULT_SETTINGS.quick, panel: DEFAULT_SETTINGS.panel })}
    >
      Back to {bindingLabel(DEFAULT_SETTINGS.quick)} and {bindingLabel(DEFAULT_SETTINGS.panel)}
    </button>
  </div>
  <label class="check">
    <input
      type="checkbox"
      checked={$stash.hotkeys}
      data-testid="search-hotkeys"
      onchange={(e) => void service.update((p) => ({ ...p, hotkeys: e.currentTarget.checked }))}
    />
    Ctrl+1 to Ctrl+5 apply your saved stash searches (only while Path of Exile is in front)
  </label>
  <ul class="hotkeys" data-testid="hotkey-lines">
    {#each hotkeys as h (h.label)}
      <li data-ok={h.ok === null ? "unknown" : h.ok}><strong>{h.label}</strong> {h.text}</li>
    {/each}
  </ul>
  {#if $stashError}<p class="error" role="alert">{$stashError}</p>{/if}
</section>

<section class="panel" aria-label="Overlay">
  <h2>Overlay</h2>
  <label class="field">
    Panel position
    <select
      data-testid="panel-position"
      value={$settingsStore.panelPosition}
      onchange={(e) => void change({ panelPosition: e.currentTarget.value as Settings["panelPosition"] })}
    >
      <option value="cursor">Next to the cursor</option>
      <option value="corner">Top right corner of the game's screen</option>
    </select>
  </label>
  <label class="check">
    <input
      type="checkbox"
      checked={$settingsStore.closeOnMouseLeave}
      data-testid="close-on-leave"
      onchange={(e) => void change({ closeOnMouseLeave: e.currentTarget.checked })}
    />
    Close the panel when the mouse leaves it (Esc, the hotkeys and switching windows always close it)
  </label>
  <label class="check">
    <input
      type="checkbox"
      checked={$stash.overlayList}
      data-testid="overlay-list"
      onchange={(e) => void service.update((p) => ({ ...p, overlayList: e.currentTarget.checked }))}
    />
    List your saved stash searches in the panel; click one to apply it
  </label>
  <h3>Clipboard</h3>
  <label class="check">
    <input
      type="checkbox"
      checked={$settingsStore.restoreClipboard}
      data-testid="restore-clipboard"
      onchange={(e) => void change({ restoreClipboard: e.currentTarget.checked })}
    />
    Put my clipboard back after checking an item
  </label>
  {#if !$settingsStore.restoreClipboard}
    <p class="muted" data-testid="restore-off-note">
      With this off, the item text stays on your clipboard, and an item text that was on it before is lost.
    </p>
  {/if}
  <p class="feedback" role="status" data-testid="settings-message">{message}</p>
</section>

<section class="panel" aria-label="Notices">
  <h2>Good to know</h2>
  <p>ELO supports Path of Exile in windowed fullscreen and the English game client only.</p>
  <p data-testid="disclaimer">{GGG_DISCLAIMER}</p>
  <p>
    Stash search fragments by <button type="button" class="link" onclick={() => link("https://poe.re")}>poe.re</button>.
    Prices from <button type="button" class="link" onclick={() => link("https://poe.ninja")}>poe.ninja</button>.
  </p>
</section>

<style>
  .panel {
    margin-top: 24px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 16px 20px;
    color: var(--text-2);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  h2,
  h3 {
    margin: 0;
    font-size: 16px;
    color: var(--text);
  }
  h3 {
    font-size: 14px;
  }
  .panel p {
    margin: 0;
  }
  .muted {
    color: var(--text-muted);
    font-size: 13px;
  }
  .rows {
    display: grid;
    grid-template-columns: max-content 1fr;
    gap: 4px 20px;
    margin: 0;
  }
  dt {
    color: var(--text-muted);
  }
  dd {
    margin: 0;
    color: var(--text);
  }
  .check {
    display: flex;
    gap: 8px;
    align-items: center;
    color: var(--text);
  }
  .field {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 12px;
    color: var(--text-muted);
    max-width: 320px;
  }
  select {
    background: var(--surface-input);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-control);
    padding: 6px 10px;
    font: inherit;
  }
  .actions {
    display: flex;
    gap: 8px;
  }
  button {
    font: inherit;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 6px 12px;
    cursor: pointer;
  }
  button:disabled {
    opacity: 0.5;
    cursor: default;
  }
  .hotkeys {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .hotkeys li[data-ok="false"] {
    color: var(--price-check);
  }
  .error {
    color: var(--danger);
  }
  .feedback {
    min-height: 1em;
    font-size: 12px;
    color: var(--text-muted);
  }
  .link {
    border: none;
    padding: 0;
    color: var(--accent);
    text-decoration: underline;
  }
</style>
