<script lang="ts">
  import { onMount } from "svelte";
  import CheckResult from "../lib/check/CheckResult.svelte";
  import type { OverlayController, OverlayState } from "../lib/overlay/controller";

  let { controller }: { controller: OverlayController } = $props();
  let current: OverlayState = $state({ kind: "hidden" });

  onMount(() => controller.subscribe((s) => (current = s)));

  // Positions are in monitor coordinates; the overlay window covers the game monitor.
  const left = (s: Exclude<OverlayState, { kind: "hidden" }>) => s.position.x - s.bounds.x;
  const top = (s: Exclude<OverlayState, { kind: "hidden" }>) => s.position.y - s.bounds.y;
</script>

<svelte:window onkeydown={(e) => e.key === "Escape" && controller.escape()} />

{#if current.kind === "bubble"}
  <div
    class="bubble tone-{current.tone}"
    style="left: {left(current)}px; top: {top(current)}px"
    role="status"
    data-testid="overlay-bubble"
  >
    {current.text}
  </div>
{:else if current.kind === "panel"}
  <div class="panel-holder" style="left: {left(current)}px; top: {top(current)}px" data-testid="overlay-panel">
    <CheckResult check={current.check} />
  </div>
{/if}

<style>
  :global(html),
  :global(body.overlay) {
    background: transparent;
    overflow: hidden;
  }
  .bubble,
  .panel-holder {
    position: fixed;
  }
  /* The panel is at most as tall as the monitor; long content scrolls inside it. */
  .panel-holder {
    width: 480px;
    max-height: 100vh;
    overflow-y: auto;
  }
  .bubble {
    font-family: var(--font-heading);
    font-weight: 700;
    font-size: 15px;
    letter-spacing: 0.04em;
    border-radius: var(--radius-control);
    padding: 8px 14px;
    white-space: nowrap;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.5);
  }
  .tone-keep {
    background: var(--keep);
    color: var(--bg);
  }
  .tone-check {
    background: var(--price-check);
    color: var(--bg);
  }
  .tone-none,
  .tone-neutral {
    background: var(--border-strong);
    color: var(--text);
  }
  .tone-message {
    background: var(--surface);
    color: var(--text-2);
    border: 1px solid var(--border-strong);
    font-family: var(--font-body);
    font-weight: 500;
    font-size: 13px;
    letter-spacing: 0;
  }
</style>
