<script lang="ts">
  import CheckResult from "../lib/check/CheckResult.svelte";
  import { evaluateItem } from "../lib/check/evaluate";
  import { loadDevFixtures, snapshotSource } from "../lib/snapshot/source";

  let text = $state("");
  const check = $derived(evaluateItem(text, $snapshotSource));
  const showDevButton = import.meta.env.DEV;
</script>

<h1>Check an item</h1>
<p class="note">In game, point at an item and press Ctrl+C, then paste it here.</p>

<div class="layout">
  <div class="input">
    <label for="item-text">Item text</label>
    <textarea id="item-text" rows="14" spellcheck="false" placeholder="Paste an item here" bind:value={text}></textarea>
    <div class="actions">
      <button type="button" onclick={() => (text = "")} disabled={!text}>Clear</button>
      {#if showDevButton && !$snapshotSource}
        <button type="button" onclick={() => void loadDevFixtures()}>Load test data (development only)</button>
      {/if}
    </div>
  </div>
  <CheckResult {check} />
</div>

<style>
  .note {
    color: var(--text-muted);
  }
  .layout {
    display: flex;
    gap: 24px;
    align-items: flex-start;
    flex-wrap: wrap;
  }
  .input {
    flex: 1 1 340px;
    max-width: 520px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  label {
    font-size: 12px;
    color: var(--text-muted);
  }
  textarea {
    background: var(--surface-input);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-control);
    padding: 10px 12px;
    font-family: var(--font-mono);
    font-size: 12px;
    resize: vertical;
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
    padding: 8px 12px;
    cursor: pointer;
  }
  button:disabled {
    opacity: 0.5;
    cursor: default;
  }
</style>
