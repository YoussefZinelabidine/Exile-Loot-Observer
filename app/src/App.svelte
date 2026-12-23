<script lang="ts">
  import WhatToFarm from "./screens/WhatToFarm.svelte";
  import StashSearch from "./screens/StashSearch.svelte";
  import CheckItem from "./screens/CheckItem.svelte";
  import DataSettings from "./screens/DataSettings.svelte";
  import { bannerText, hotkeyStatus } from "./lib/hotkeys/status";
  import { snapshotSource } from "./lib/snapshot/source";
  import { dataStatus } from "./lib/farm/status";
  import { updater } from "./lib/update";
  import FirstRun from "./screens/FirstRun.svelte";
  import { settingsLoaded, settingsStore, updateSettings } from "./lib/settings";

  const screens = [
    { id: "farm", label: "What to farm", component: WhatToFarm },
    { id: "stash", label: "Stash search", component: StashSearch },
    { id: "check", label: "Check an item", component: CheckItem },
    { id: "settings", label: "Data and settings", component: DataSettings },
  ] as const;

  type ScreenId = (typeof screens)[number]["id"];

  let current: ScreenId = $state("farm");
  const Current = $derived(screens.find((s) => s.id === current)!.component);
  let now = $state(new Date());
  $effect(() => {
    const t = setInterval(() => (now = new Date()), 60_000);
    return () => clearInterval(t);
  });
  const status = $derived(dataStatus($snapshotSource, now));
  const updates = updater();
  const updateState = updates.state;
  const banner = $derived(bannerText($hotkeyStatus));
  // The first-run screen is shown once: after the settings were read and the flag is not set.
  const firstRun = $derived($settingsLoaded && !$settingsStore.firstRunDone);
  const finishFirstRun = async () => {
    await updateSettings({ firstRunDone: true });
    // Even if saving failed the player has seen it: do not show it again until the next start.
    settingsStore.update((s) => ({ ...s, firstRunDone: true }));
  };
</script>

{#if !$settingsLoaded}
  <!-- the settings come from Rust a moment after start: show nothing until then, so the first-run screen cannot flash -->
{:else if firstRun}
  <FirstRun done={finishFirstRun} />
{:else}
<div class="shell">
  <nav class="menu" aria-label="Main menu">
    <div class="brand">ELO</div>
    {#each screens as s (s.id)}
      <button
        type="button"
        class:active={current === s.id}
        aria-current={current === s.id ? "page" : undefined}
        onclick={() => (current = s.id)}
      >
        {s.label}
      </button>
    {/each}
    {#if $updateState.kind === "available" || $updateState.kind === "installing"}
      <div class="update" data-testid="update-card">
        <span>Update available — v{$updateState.version}</span>
        <button type="button" disabled={$updateState.kind === "installing"} onclick={() => void updates.install()}>
          {$updateState.kind === "installing" ? "Installing…" : "Install and restart"}
        </button>
      </div>
    {/if}
    <div class="status" data-testid="sidebar-status" data-tone={status.tone}>
      {#if status.text}{status.text}{:else}No data loaded{/if}
      {#if status.sub}<br />{status.sub}{/if}
    </div>
  </nav>
  <main class="content">
    {#if banner}
      <div class="banner" role="alert" data-testid="hotkey-banner">
        <span>{banner}</span>
        <button type="button" onclick={() => (current = "settings")}>Data and settings</button>
      </div>
    {/if}
    <Current />
  </main>
</div>
{/if}

<style>
  .update {
    margin: 12px 0 0;
    padding: 10px 12px;
    border: 1px solid var(--accent);
    border-radius: var(--radius-control);
    font-size: 12px;
    color: var(--text);
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .update button {
    font: inherit;
    font-size: 12px;
    color: var(--bg);
    background: var(--accent);
    border: none;
    border-radius: var(--radius-control);
    padding: 5px 8px;
    cursor: pointer;
  }
  .update button:disabled {
    opacity: 0.6;
  }
  .shell {
    display: flex;
    height: 100vh;
  }
  .menu {
    width: 220px;
    flex-shrink: 0;
    background: var(--surface);
    border-right: 1px solid var(--border);
    padding: 16px 12px;
    display: flex;
    flex-direction: column;
    gap: 4px;
  }
  .brand {
    font-family: var(--font-heading);
    font-weight: 700;
    font-size: 20px;
    padding: 4px 12px 16px;
  }
  .menu button {
    background: transparent;
    color: var(--text-2);
    border: 1px solid transparent;
    border-radius: var(--radius-control);
    padding: 10px 12px;
    text-align: left;
    font: inherit;
    cursor: pointer;
  }
  .menu button:hover {
    background: var(--surface-input);
  }
  .menu button.active {
    background: var(--surface-input);
    border-color: var(--border-strong);
    color: var(--text);
  }
  .status {
    margin-top: auto;
    padding: 12px;
    font-size: 12px;
    line-height: 1.5;
    color: var(--text-muted);
  }
  .status[data-tone="amber"] {
    color: var(--price-check);
  }
  .status[data-tone="red"] {
    color: var(--danger);
  }
  .banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
    margin-bottom: 20px;
    padding: 12px 16px;
    background: var(--surface);
    color: var(--text);
    border: 1px solid var(--price-check-border);
    border-radius: var(--radius-control);
  }
  .banner button {
    flex-shrink: 0;
    font: inherit;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 6px 12px;
    cursor: pointer;
  }
  .content {
    flex: 1;
    overflow: auto;
    padding: 24px 32px;
  }
</style>