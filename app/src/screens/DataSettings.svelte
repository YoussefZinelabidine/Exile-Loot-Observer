<script lang="ts">
  import { freshnessLine } from "../lib/check/evaluate";
  import { snapshotSource, snapshotStatus } from "../lib/snapshot/source";
</script>

<h1>Data and settings</h1>
<p class="note">Coming in Phase 4.</p>

<section class="panel data" aria-label="Game data">
  <h2>Game data</h2>
  {#if $snapshotSource}
    <p data-testid="data-freshness">{freshnessLine($snapshotSource.freshness)}</p>
  {:else}
    <p data-testid="data-freshness">No data yet.</p>
  {/if}
  <p class="muted" data-testid="data-status">
    {#if $snapshotStatus.status === "no_data_source"}No data source configured.{:else}{$snapshotStatus.message}{/if}
    {#if $snapshotStatus.checkedAt} (checked {$snapshotStatus.checkedAt}){/if}
  </p>
</section>

<section class="panel">
  <p>This product isn't affiliated with or endorsed by Grinding Gear Games in any way.</p>
  <p>ELO supports Path of Exile in windowed fullscreen and the English game client only.</p>
  <p>Stash search fragments by <a href="https://poe.re" target="_blank" rel="noopener noreferrer">poe.re</a></p>
</section>

<style>
  .note {
    color: var(--text-muted);
  }
  .panel {
    margin-top: 24px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 16px 20px;
    color: var(--text-2);
  }
  .data h2 {
    font-size: 16px;
    margin-bottom: 8px;
  }
  .muted {
    color: var(--text-muted);
  }
  .panel p {
    margin: 0 0 8px;
  }
  .panel p:last-child {
    margin-bottom: 0;
  }
</style>