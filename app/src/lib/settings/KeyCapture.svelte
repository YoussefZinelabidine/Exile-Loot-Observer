<script lang="ts">
  import { bindingLabel, captureKey, type Binding } from ".";

  let {
    label,
    value,
    onchange,
  }: {
    label: string;
    value: Binding;
    /** Called with a binding that passed the key rules; it may still be refused (duplicate, Ctrl+1..5) by the caller. */
    onchange: (b: Binding) => Promise<string | null> | string | null;
  } = $props();

  const capId = $derived(`cap-${label.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`);
  let capturing = $state(false);
  let error = $state("");

  async function onkeydown(e: KeyboardEvent) {
    if (!capturing) return;
    e.preventDefault();
    e.stopPropagation();
    const c = captureKey(e);
    if (c.kind === "waiting") return;
    if (c.kind === "cancel") {
      capturing = false;
      error = "";
      return;
    }
    if (c.kind === "refused") {
      error = c.reason;
      return;
    }
    const problem = await onchange(c.binding);
    error = problem ?? "";
    if (!problem) capturing = false;
  }
</script>

<div class="capture">
  <span class="name" id={capId}>{label}</span>
  <button
    type="button"
    class="field"
    class:active={capturing}
    aria-labelledby={capId}
    data-testid="capture-{label}"
    onclick={() => ((capturing = true), (error = ""))}
    onblur={() => (capturing = false)}
    {onkeydown}
  >
    {capturing ? "Press the new keys (Esc to cancel)" : bindingLabel(value)}
  </button>
  {#if value.ctrl && value.alt}
    <span class="hint">Ctrl+Alt is AltGr on many keyboards and can type a character. If this key does not work in game, pick another.</span>
  {/if}
  {#if error}<span class="error" role="alert">{error}</span>{/if}
</div>

<style>
  .capture {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
  }
  .name {
    min-width: 110px;
    color: var(--text-2);
  }
  .field {
    min-width: 220px;
    font: inherit;
    font-family: var(--font-mono);
    color: var(--text);
    background: var(--surface-input);
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 6px 12px;
    cursor: pointer;
    text-align: left;
  }
  .field.active {
    border-color: var(--accent);
  }
  .hint {
    color: var(--text-muted);
    font-size: 12px;
    flex-basis: 100%;
  }
  .error {
    color: var(--danger);
    font-size: 12px;
    flex-basis: 100%;
  }
</style>
