<script lang="ts">
  import { onMount } from "svelte";
  import CheckResult from "../lib/check/CheckResult.svelte";
  import type { Point, Rect } from "../lib/overlay/bridge";
  import { insideRect } from "../lib/overlay/layout";
  import type { OverlayController, OverlayState } from "../lib/overlay/controller";

  import type { ApplyResult, OverlayStashList } from "../lib/stash-search/actions";

  /** The saved stash searches (job P4-F3): the list Rust holds, and the click that applies one. */
  interface StashSource {
    get(): Promise<OverlayStashList>;
    onChange(cb: (l: OverlayStashList) => void): () => void;
    apply(slot: number): Promise<ApplyResult>;
  }

  let {
    controller,
    setPanelRect,
    stash,
    closeOnMouseLeave = () => false,
    cursorPosition,
    leavePollMs = 120,
  }: {
    controller: OverlayController;
    setPanelRect: (rect: Rect | null, seq: number) => Promise<void>;
    stash?: StashSource;
    /** Setting: close the panel after the mouse was on it and then left it. */
    closeOnMouseLeave?: () => boolean;
    cursorPosition?: () => Promise<Point>;
    leavePollMs?: number;
  } = $props();
  let current: OverlayState = $state({ kind: "hidden" });
  let stashList: OverlayStashList = $state({ show: false, items: [] });
  let stashNote = $state("");

  onMount(() => {
    const offs = [controller.subscribe((s) => (current = s))];
    if (stash) {
      stash.get().then((l) => (stashList = l)).catch(() => {});
      offs.push(stash.onChange((l) => (stashList = l)));
    }
    return () => offs.forEach((off) => off());
  });

  async function applySearch(slot: number) {
    stashNote = "";
    try {
      const r = await stash!.apply(slot);
      stashNote = r.status === "ok" ? "Applied." : r.status === "throttled" ? "Too soon, try again." : r.status === "not_foreground" ? "Path of Exile is not in front." : "Couldn't apply.";
    } catch {
      stashNote = "Couldn't apply.";
    }
  }

  // The panel is the only part of the window that takes mouse input (P3-34, answer 2): after it renders, and
  // whenever it moves or changes size, its rectangle (window CSS pixels) goes to Rust; null while no panel is shown.
  // The bubble never takes input, so it reports nothing.
  let panelEl: HTMLElement | undefined = $state();
  let lastSent = "null";
  // The calls are asynchronous and may be applied out of order, so each carries a number that only grows; Rust
  // ignores a call that is not newer than the last it applied. It starts at the clock so a reloaded page never
  // restarts below what Rust has seen.
  let seq = Date.now();
  function report(rect: Rect | null) {
    const key = JSON.stringify(rect);
    if (key === lastSent) return;
    lastSent = key;
    setPanelRect(rect, ++seq).catch((e) => {
      lastSent = ""; // not delivered: the next measurement sends it again
      console.error("overlay: setPanelRect failed", e);
    });
  }
  $effect(() => {
    void current; // measure again whenever the state changes (new position, new content)
    const el = panelEl;
    if (!el) {
      report(null);
      return;
    }
    const measure = () => {
      const r = el.getBoundingClientRect();
      report({ x: r.left, y: r.top, width: r.width, height: r.height });
    };
    measure();
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    observer?.observe(el);
    if (el.firstElementChild) observer?.observe(el.firstElementChild);
    window.addEventListener("resize", measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  });

  // "Close when the mouse leaves the panel" (setting, off by default). Only after the mouse has been on the panel,
  // so a panel that opens next to the cursor does not close at once; a small margin avoids flicker at the edge.
  $effect(() => {
    const el = panelEl;
    const state = current;
    if (!el || state.kind !== "panel" || !closeOnMouseLeave() || !cursorPosition) return;
    let entered = false;
    const timer = setInterval(async () => {
      let p: Point;
      try {
        p = await cursorPosition();
      } catch {
        return;
      }
      const r = el.getBoundingClientRect();
      const local = { x: p.x - state.bounds.x, y: p.y - state.bounds.y };
      const box = { x: r.left, y: r.top, width: r.width, height: r.height };
      if (insideRect(local, box)) entered = true;
      else if (entered && !insideRect(local, box, 24)) controller.escape();
    }, leavePollMs);
    return () => clearInterval(timer);
  });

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
  <div
    class="panel-holder"
    style="left: {left(current)}px; top: {top(current)}px"
    data-testid="overlay-panel"
    bind:this={panelEl}
  >
    <CheckResult check={current.check} />
    {#if stash && stashList.show && stashList.items.length > 0}
      <div class="stash" data-testid="overlay-stash">
        <span class="stash-title">Stash searches</span>
        {#each stashList.items as it (it.slot)}
          <button type="button" disabled={!it.usable} onclick={() => void applySearch(it.slot)}>{it.name}</button>
        {/each}
        <span class="stash-note" role="status">{stashNote}</span>
      </div>
    {/if}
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
  .stash {
    max-width: 460px;
    margin-top: 8px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 10px 14px;
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
  }
  .stash-title {
    font-size: 12px;
    color: var(--text-muted);
    flex-basis: 100%;
  }
  .stash button {
    font: inherit;
    font-size: 13px;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 4px 10px;
    cursor: pointer;
  }
  .stash button:disabled {
    opacity: 0.5;
    cursor: default;
  }
  .stash-note {
    flex-basis: 100%;
    font-size: 12px;
    color: var(--text-muted);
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
