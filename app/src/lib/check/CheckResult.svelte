<script lang="ts">
  import { debugInfoText, UNSUPPORTED_TEXT, verdictWrongEntry, type CheckState, type ModRow, type ResultView } from "./evaluate";
  import { tauriActions, type CheckActions } from "./actions";

  let { check, actions = tauriActions }: { check: CheckState; actions?: CheckActions } = $props();
  let showWhy = $state(false);
  // What the last button press did, announced politely (the panel never takes focus from the game).
  let feedback = $state("");

  async function run(what: string, work: () => Promise<void>) {
    try {
      await work();
      feedback = what;
    } catch (e) {
      console.error("check action failed", e);
      feedback = "That didn't work. Try again.";
    }
  }
  const openTrade = (v: ResultView) => run("Trade search opened in your browser.", () => actions.openUrl(v.trade.url));
  const openLink = (url: string) => run("Opened in your browser.", () => actions.openUrl(url));
  const verdictWrong = (v: ResultView) =>
    run("Logged. Thanks.", async () => actions.logVerdictWrong(verdictWrongEntry(v, await actions.appVersion())));
  const copyDebug = (v: ResultView) =>
    run("Debug info copied.", async () => actions.copyDebugInfo(debugInfoText(v, await actions.appVersion())));
  const num = (x: number | null) => (x === null ? "–" : x.toFixed(3));

  const pct = (x: number) => `${Math.round(x * 100)}%`;
</script>

{#snippet modList(rows: ModRow[])}
  <ul class="mods">
    {#each rows as m, i (i)}
      <li
        class:counted={m.counted}
        class:reason={m.reason !== null}
        class:open={m.open}
        data-counted={m.counted}
        data-reason={m.reason ?? undefined}
      >
        <span class="text">
          {#if m.counted}<span class="sr-only">Wanted by this build: </span>{/if}
          {#if m.reason}<span class="sr-only">Reason for the verdict: </span>{/if}
          {m.text}{#if m.tag && !m.reason}<span class="tag">{m.tag}</span>{/if}{#if m.reason}<span class="badge">fractured core mod</span>{/if}
        </span>
        <span class="tiers">
          <span class="roll">{m.rollTier ?? ""}</span>
          <span class="demand">{m.open ? "" : (m.demandTier ?? "–")}</span>
        </span>
      </li>
    {/each}
  </ul>
{/snippet}

<!-- One polite live region: a new result is announced without stealing focus. -->
<div class="result" aria-live="polite" aria-atomic="true">
  {#if check.kind === "no_data"}
    <section class="panel message" data-state="no_data">
      <h2>No data yet</h2>
      <p>ELO hasn't loaded its game data, so it can't check items yet.</p>
    </section>
  {:else if check.kind === "unsupported"}
    <section class="panel" aria-label="Item verdict" data-state="unsupported_item" data-tone="neutral">
      <div class="head">
        <div class="title"><span class="name" data-testid="unsupported-title">{check.title}</span></div>
        <span class="word tone-neutral" data-testid="verdict-word">NOT SCORED</span>
      </div>
      <p class="headline">{UNSUPPORTED_TEXT}</p>
    </section>
  {:else if check.kind === "error"}
    <section class="panel message" data-state={check.code}>
      <h2>
        {#if check.code === "unidentified"}Unidentified item
        {:else if check.code === "unsupported_language"}Language not supported
        {:else}Not an item{/if}
      </h2>
      <p>{check.message}</p>
    </section>
  {:else if check.kind === "result"}
    {@const v = check.view}
    <section class="panel" aria-label="Item verdict" data-state={v.word} data-tone={v.tone}>
      <div class="head">
        <div class="title">
          <span class="sub">
            {v.item.rarity} · Item level {v.item.ilvl}{#if v.item.corrupted}
              · <span class="danger">Corrupted</span>{/if}
          </span>
          <span class="name">{v.item.name ?? v.item.base}</span>
          {#if v.item.name}<span class="sub">{v.item.base}</span>{/if}
        </div>
        <span class="word tone-{v.tone}" data-testid="verdict-word">{v.word}</span>
      </div>

      <p class="headline">{v.headline}</p>

      {#each v.notes as n (n.kind)}
        <span class="note note-{n.kind}">{n.text}</span>
      {/each}

      {#if v.price}
        <p class="price" data-testid="price">
          {#if v.price.chaos !== null}Price: about {v.price.chaos} chaos (poe.ninja){:else}No price listed{/if}
        </p>
      {/if}

      {#if v.mods.length > 0}
        {@render modList(v.mods)}
      {/if}

      {#if v.unrecognised.length > 0}
        <div class="unrecognised" data-testid="unrecognised">
          <span class="label">Not recognised</span>
          <ul>
            {#each v.unrecognised as line (line)}<li>{line}</li>{/each}
          </ul>
        </div>
      {/if}

      <button
        type="button"
        class="trade"
        data-testid="open-trade"
        title={v.trade.summary}
        onclick={() => void openTrade(v)}
      >
        Open trade search
      </button>

      {#if v.word !== "NOT SCORED"}
        <button
          type="button"
          class="why-toggle"
          aria-expanded={showWhy}
          aria-controls="why-panel"
          onclick={() => (showWhy = !showWhy)}
        >
          Why?
        </button>
      {/if}

      <div id="why-panel">
        {#if showWhy}
          <div class="why" data-testid="why">
            <h3>{v.why.title}</h3>
            <p class="muted">{v.why.subtitle}</p>
            {#if v.why.buyer}
              <p class="muted">This build: n = {v.why.buyer.accounts} · fit {pct(v.why.fit ?? 0)}</p>
            {:else}
              <p class="muted">No build is named.</p>
            {/if}

            {#each v.why.reasons as r (r)}<p class="reason">{r}</p>{/each}

            {#if v.why.coreMods.length > 0}
              <h4>Core mods on this item</h4>
              {#each v.why.coreMods as m, i (i)}
                <div class="core">
                  <div class="line">
                    <span>{m.text}</span>
                    <span>{m.rollTier ?? ""} · <strong class="demand">{m.demandTier ?? "–"}</strong></span>
                  </div>
                  {#if m.share !== null}
                    <span class="share" data-testid="mod-numbers">
                      On {pct(m.share)} of this build's items · demand {num(m.demand)} (cautious {num(m.demandLow)})
                    </span>
                  {/if}
                </div>
              {/each}
            {/if}

            {#if v.why.notWanted.length > 0}
              <ul class="not-wanted">
                {#each v.why.notWanted as m, i (i)}
                  <li><span>{m.text}</span><span>not wanted by this build</span></li>
                {/each}
              </ul>
            {/if}

            {#if v.why.builds.length > 0}
              <h4>Other builds that fit</h4>
              <div class="others">
                {#each v.why.builds as o (o.id)}
                  <span>{o.label}</span>
                  <span class="bar"
                    ><span class:best={o.best} style="width: {Math.min(100, Math.round(o.fit * 100))}%"></span></span
                  >
                  <span class="fit">{pct(o.fit)}</span>
                {/each}
              </div>
            {/if}

            <p class="fresh" data-testid="freshness">{v.why.freshness}</p>

            <div class="links">
              {#each v.links as l (l.label)}
                <button type="button" class="link" onclick={() => void openLink(l.url)}>{l.label}</button>
              {/each}
            </div>
            <div class="actions">
              <button type="button" data-testid="verdict-wrong" onclick={() => void verdictWrong(v)}>Verdict wrong</button>
              <button type="button" data-testid="copy-debug" onclick={() => void copyDebug(v)}>Copy debug info</button>
            </div>
          </div>
        {/if}
      </div>
      <p class="feedback" data-testid="feedback" role="status">{feedback}</p>
    </section>
  {/if}
</div>

<style>
  .sr-only {
    position: absolute;
    width: 1px;
    height: 1px;
    margin: -1px;
    padding: 0;
    overflow: hidden;
    clip: rect(0, 0, 0, 0);
    white-space: nowrap;
    border: 0;
  }
  .panel {
    max-width: 460px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 20px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .message h2 {
    font-size: 18px;
  }
  .message p {
    margin: 0;
    color: var(--text-2);
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .title {
    display: flex;
    flex-direction: column;
    gap: 4px;
    min-width: 0;
  }
  .sub {
    font-size: 12px;
    color: var(--text-muted);
  }
  .name {
    font-family: var(--font-heading);
    font-size: 17px;
    font-weight: 600;
  }
  .danger {
    color: var(--danger);
  }
  .word {
    font-family: var(--font-heading);
    font-weight: 700;
    font-size: 14px;
    letter-spacing: 0.04em;
    border-radius: var(--radius-control);
    padding: 8px 12px;
    white-space: nowrap;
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
  .headline {
    margin: 0;
    font-size: 13px;
    color: var(--text-2);
    line-height: 1.4;
  }
  .note {
    align-self: flex-start;
    font-size: 12px;
    border: 1px solid var(--border-strong);
    border-radius: 6px;
    padding: 4px 8px;
    color: var(--text-2);
  }
  .note-low_data,
  .note-not_validated {
    color: var(--price-check);
    border-color: var(--price-check-border);
  }
  .price {
    margin: 0;
    font-weight: 600;
  }
  .mods {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .mods li {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 12px;
    border-radius: var(--radius-control);
    padding: 10px 12px;
    font-size: 14px;
    color: var(--text-faint);
  }
  .mods li.counted,
  .mods li.reason {
    background: var(--highlight);
    color: var(--text);
  }
  .mods li.open {
    font-style: italic;
  }
  .tag {
    margin-left: 8px;
    font-size: 11px;
    color: var(--text-muted);
  }
  .badge {
    margin-left: 8px;
    font-size: 11px;
    color: var(--price-check);
    border: 1px solid var(--price-check-border);
    border-radius: 6px;
    padding: 1px 6px;
  }
  .tiers {
    display: flex;
    gap: 6px;
    align-items: center;
    font-size: 12px;
  }
  .counted .tiers .roll {
    color: var(--text-muted);
  }
  .demand {
    display: inline-block;
    width: 18px;
    text-align: center;
    font-weight: 700;
  }
  .counted .demand {
    color: var(--demand-tier);
  }
  .unrecognised {
    font-size: 12px;
    color: var(--text-muted);
  }
  .unrecognised ul {
    margin: 4px 0 0;
    padding-left: 18px;
    font-family: var(--font-mono);
  }
  .why-toggle {
    min-height: 44px;
    font: inherit;
    font-weight: 600;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    cursor: pointer;
  }
  .trade,
  .links button,
  .actions button {
    min-height: 36px;
    font: inherit;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 6px 12px;
    cursor: pointer;
  }
  .trade {
    min-height: 44px;
    font-weight: 600;
    border-color: var(--accent);
  }
  .links,
  .actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }
  .feedback {
    margin: 0;
    min-height: 1em;
    font-size: 12px;
    color: var(--text-muted);
  }
  .why {
    display: flex;
    flex-direction: column;
    gap: 10px;
    border-top: 1px solid var(--border);
    padding-top: 14px;
  }
  .why h3 {
    font-size: 16px;
  }
  .why h4 {
    margin: 4px 0 0;
    font-size: 12px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--text-muted);
  }
  .muted,
  .fresh {
    margin: 0;
    font-size: 12px;
    color: var(--text-muted);
  }
  .reason {
    margin: 0;
    font-size: 13px;
    color: var(--text-2);
  }
  .core {
    display: flex;
    flex-direction: column;
    gap: 4px;
    background: var(--highlight);
    border-radius: var(--radius-control);
    padding: 10px 12px;
  }
  .core .line {
    display: flex;
    justify-content: space-between;
    font-size: 14px;
  }
  .core strong {
    color: var(--demand-tier);
  }
  .share {
    font-size: 12px;
    color: var(--text-2);
  }
  .not-wanted {
    list-style: none;
    margin: 0;
    padding: 0 12px;
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 13px;
    color: var(--text-faint);
  }
  .not-wanted li {
    display: flex;
    justify-content: space-between;
    gap: 12px;
  }
  .others {
    display: grid;
    grid-template-columns: minmax(0, 1fr) 120px 48px;
    gap: 10px;
    align-items: center;
    font-size: 13px;
  }
  .bar {
    height: 8px;
    background: var(--border);
    border-radius: 4px;
    display: block;
  }
  .bar span {
    display: block;
    height: 8px;
    background: var(--accent);
    border-radius: 4px;
  }
  .bar span.best {
    background: var(--keep);
  }
  .fit {
    text-align: right;
    color: var(--text-2);
  }
</style>
