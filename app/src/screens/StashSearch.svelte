<script lang="ts">
  import { openUrl } from "@tauri-apps/plugin-opener";
  import { bindingLabel, settingsStore } from "../lib/settings";
  import { snapshotSource } from "../lib/snapshot/source";
  import {
    tauriStashActions,
    type StashActions,
  } from "../lib/stash-search/actions";
  import {
    acknowledge,
    addSaved,
    buildSearch,
    buildsFor,
    defaultSelections,
    itemTypes,
    listChoices,
    loosen,
    MAX_SAVED,
    MAX_SEARCH_LENGTH,
    MIN_ROLL_LABEL,
    MODE_LABEL,
    plain,
    removeSaved,
    stashService,
    splitSearch,
    type MatchMode,
    type MinRoll,
    type SavedSearch,
    type SearchSettings,
    type StashService,
  } from "../lib/stash-search";

  let {
    actions = tauriStashActions,
    service = stashService(),
  }: { actions?: Pick<StashActions, "copy">; service?: StashService } = $props();
  // The saved searches and the two in-game settings live in the service (shared with Data and settings).
  // The service is fixed for the life of the screen.
  // svelte-ignore state_referenced_locally
  const prefsStore = service.prefs;
  // svelte-ignore state_referenced_locally
  const rebuiltStore = service.rebuilt;
  // svelte-ignore state_referenced_locally
  const saveError = service.error;
  const prefs = $derived($prefsStore);
  const rebuilt = $derived($rebuiltStore);

  let itemClass = $state("");
  let buildId = $state("");
  let showAll = $state(false);
  let mode: MatchMode = $state("any");
  let selections: SearchSettings["selections"] = $state([]);
  let message = $state("");
  let saveName = $state("");
  /** A sixth search waiting for the player to say which one it replaces. */
  let pendingName: string | null = $state(null);
  let split: ReturnType<typeof splitSearch> | "failed" | null = $state(null);

  const snap = $derived($snapshotSource);
  const types = $derived(snap ? itemTypes(snap.patch) : []);
  const builds = $derived(snap && itemClass ? buildsFor(snap.daily, itemClass) : []);

  // Keep the pickers valid whenever the data or the choice changes; picking resets the ticks to the defaults.
  let lastKey = "";
  $effect(() => {
    if (!snap) return;
    if (!types.some((t) => t.id === itemClass)) itemClass = types[0]?.id ?? "";
    if (itemClass && !builds.some((b) => b.id === buildId)) buildId = builds[0]?.id ?? "";
    const key = `${itemClass}/${buildId}`;
    if (itemClass && buildId && key !== lastKey) {
      lastKey = key;
      const { choices: c } = listChoices(snap.patch, snap.daily, itemClass, buildId, false);
      selections = defaultSelections(c);
      split = null;
    }
  });

  const listing = $derived(
    snap && itemClass && buildId ? listChoices(snap.patch, snap.daily, itemClass, buildId, showAll) : { choices: [], unmatched: 0 },
  );
  const settings: SearchSettings = $derived({ itemClass, buildId, selections, mode, showAll });
  const built = $derived(snap && itemClass && buildId ? buildSearch(snap.patch, snap.daily, settings) : null);

  const isTicked = (key: string) => selections.some((s) => s.key === key);
  const rollOf = (key: string): MinRoll => selections.find((s) => s.key === key)?.minRoll ?? "gate";
  function toggle(key: string, on: boolean) {
    split = null;
    selections = on ? [...selections, { key, minRoll: "gate" }] : selections.filter((s) => s.key !== key);
  }
  function setRoll(key: string, minRoll: MinRoll) {
    split = null;
    selections = selections.map((s) => (s.key === key ? { ...s, minRoll } : s));
  }

  async function run(work: () => Promise<string>) {
    try {
      message = await work();
    } catch (e) {
      console.error("stash search action failed", e);
      message = "That didn't work. Try again.";
    }
  }
  const copy = (text: string, id?: string) =>
    run(async () => {
      await actions.copy(text);
      if (id) await savePrefs((p) => ({ ...p, searches: acknowledge(p.searches, id) }));
      return "Copied. Paste it into the stash search box.";
    });

  // --- saved searches ---------------------------------------------------------------------------------------
  const savePrefs = (change: Parameters<StashService["update"]>[0]) => service.update(change);
  $effect(() => {
    if ($saveError) message = $saveError;
  });

  function save(replaceId?: string) {
    if (!built || built.length === 0) return;
    const name = pendingName ?? (saveName || `${types.find((t) => t.id === itemClass)?.label ?? itemClass} search`);
    const r = addSaved(prefs.searches, { name, settings: plain(settings), lastString: built.search }, replaceId);
    if (r.kind === "needs_replace") {
      pendingName = name;
      return;
    }
    pendingName = null;
    saveName = "";
    message = r.kind === "added" ? `Saved as "${name}".` : `Replaced with "${name}".`;
    void savePrefs((p) => ({ ...p, searches: r.list }));
  }

  function open(s: SavedSearch) {
    itemClass = s.settings.itemClass;
    buildId = s.settings.buildId;
    lastKey = `${itemClass}/${buildId}`; // keep the saved ticks instead of the defaults
    mode = s.settings.mode;
    showAll = s.settings.showAll;
    selections = plain(s.settings.selections);
    split = null;
    message = `Opened "${s.name}".`;
  }

  const labelOf = (s: SavedSearch) => {
    const t = types.find((x) => x.id === s.settings.itemClass)?.label ?? s.settings.itemClass;
    const b = snap ? buildsFor(snap.daily, s.settings.itemClass).find((x) => x.id === s.settings.buildId)?.label : undefined;
    return `${t} · ${b ?? s.settings.buildId}`;
  };

  const openPoere = () => run(async () => (await openUrl("https://poe.re"), "Opened poe.re in your browser."));
  const tone = (status: string) => (status === "over" ? "red" : status === "amber" ? "amber" : "ok");
</script>

<h1>Stash search</h1>
<p class="note">
  Tick the mods you want, copy the string and paste it into the stash search box (Ctrl+F) in game: only the matching
  items light up.
</p>

{#if !snap}
  <section class="panel" data-testid="no-data">
    <h2>No data yet</h2>
    <p>ELO hasn't loaded its game data, so it can't build searches yet.</p>
  </section>
{:else}
  <div class="layout">
    <section class="panel" aria-label="Search builder">
      <div class="row">
        <label>
          Item type
          <select bind:value={itemClass} data-testid="item-type">
            {#each types as t (t.id)}<option value={t.id}>{t.label}</option>{/each}
          </select>
        </label>
        <label>
          Build
          <select bind:value={buildId} data-testid="build">
            {#each builds as b (b.id)}<option value={b.id}>{b.label} (n = {b.accounts})</option>{/each}
          </select>
        </label>
      </div>

      <h2>Mods</h2>
      <ul class="mods" data-testid="mods">
        {#each listing.choices as c (c.key)}
          <li class:ticked={isTicked(c.key)}>
            <label class="tick">
              <input
                type="checkbox"
                checked={isTicked(c.key)}
                onchange={(e) => toggle(c.key, e.currentTarget.checked)}
                aria-label={c.text}
              />
              <span class="text">{c.text}</span>
              {#if c.demandTier}<span class="tier" title="Demand tier for this build">{c.demandTier}</span>{/if}
              {#if !c.core}<span class="other">not a core mod</span>{/if}
            </label>
            {#if isTicked(c.key)}
              <select
                class="roll"
                aria-label="Minimum roll for {c.text}"
                value={rollOf(c.key)}
                onchange={(e) => setRoll(c.key, e.currentTarget.value as MinRoll)}
              >
                {#each Object.entries(MIN_ROLL_LABEL) as [v, label] (v)}<option value={v}>{label}</option>{/each}
              </select>
            {/if}
          </li>
        {/each}
      </ul>
      {#if listing.unmatched > 0}
        <p class="muted">{listing.unmatched} core mod{listing.unmatched === 1 ? " has" : "s have"} no search text yet.</p>
      {/if}
      <label class="inline">
        <input type="checkbox" bind:checked={showAll} data-testid="show-all" /> Show all mods
      </label>

      <fieldset>
        <legend>Match</legend>
        {#each Object.entries(MODE_LABEL) as [v, label] (v)}
          <label class="inline">
            <input type="radio" name="mode" value={v} bind:group={mode} onchange={() => (split = null)} /> {label}
          </label>
        {/each}
      </fieldset>
    </section>

    <section class="panel" aria-label="Search string">
      <h2>Search</h2>
      {#if built}
        <textarea readonly rows="5" data-testid="search-string" aria-label="Search string">{built.search}</textarea>
        <p class="counter {tone(built.status)}" data-testid="counter" data-status={built.status}>
          {built.length} / {MAX_SEARCH_LENGTH}
          {#if built.status === "over"}· too long for the game's search box{:else if built.status === "amber"}· close to the limit{/if}
        </p>
        <div class="actions">
          <button type="button" data-testid="copy" disabled={built.length === 0 || built.status === "over"} onclick={() => void copy(built.search)}>
            Copy
          </button>
        </div>
        <p class="muted">Paste it into the stash search box in game, or use the in-game list or the hotkeys below.</p>
        {#if built.dropped.length > 0}
          <p class="muted" data-testid="dropped-note">
            {built.dropped.length} ticked mod{built.dropped.length === 1 ? " is" : "s are"} not in the current data and left out.
          </p>
        {/if}
        {#each built.terms.filter((t) => t.note) as t (t.key)}
          <p class="muted" data-testid="term-note">{t.key.split("|").slice(1).join("|")}: {t.note}.</p>
        {/each}

        {#if built.status === "over"}
          <div class="fix" data-testid="fixes">
            <p>Two ways to make it fit:</p>
            <div class="actions">
              <button type="button" data-testid="loosen" onclick={() => ((selections = loosen(settings).selections), (split = null))}>
                Loosen rolls (any roll)
              </button>
              <button
                type="button"
                data-testid="split"
                onclick={() => {
                  if (snap) split = splitSearch(snap.patch, snap.daily, settings) ?? "failed";
                }}
              >
                Split into two searches
              </button>
            </div>
          </div>
        {/if}
        {#if split === "failed"}
          <p class="counter red" data-testid="split-failed">Even two searches are too long. Untick some mods.</p>
        {:else if split}
          {#if mode !== "any"}
            <p class="muted" data-testid="split-note">Two searches are not the same as one: each only checks its own mods, so the match rule applies to each half.</p>
          {/if}
          {#each split as part, i (i)}
            <div class="part" data-testid="split-part">
              <textarea readonly rows="3" aria-label="Search {i + 1} of 2">{part.search}</textarea>
              <p class="counter {tone(part.status)}">{part.length} / {MAX_SEARCH_LENGTH}</p>
              <div class="actions">
                <button type="button" onclick={() => void copy(part.search)}>Copy search {i + 1}</button>
              </div>
            </div>
          {/each}
        {/if}

        <h3>Save this search</h3>
        {#if pendingName !== null}
          <div class="fix" data-testid="replace">
            <p>You have {MAX_SAVED} saved searches. Which one should "{pendingName}" replace?</p>
            <div class="actions">
              {#each prefs.searches as s (s.id)}
                <button type="button" onclick={() => save(s.id)}>{s.name}</button>
              {/each}
              <button type="button" onclick={() => (pendingName = null)}>Cancel</button>
            </div>
          </div>
        {:else}
          <div class="actions">
            <input type="text" placeholder="Name" aria-label="Name for the saved search" maxlength="40" bind:value={saveName} />
            <button type="button" data-testid="save" disabled={built.length === 0} onclick={() => save()}>Save</button>
          </div>
        {/if}
      {/if}
      <p class="feedback" role="status" data-testid="message">{message}</p>
    </section>
  </div>

  <section class="panel saved" aria-label="Saved searches">
    <h2>Saved searches ({prefs.searches.length} of {MAX_SAVED})</h2>
    {#if prefs.searches.length === 0}
      <p class="muted">Nothing saved yet.</p>
    {/if}
    <ul data-testid="saved-list">
      {#each rebuilt as r, i (r.saved.id)}
        <li>
          <div class="head">
            <strong>{r.saved.name}</strong>
            <span class="muted">{labelOf(r.saved)}</span>
            {#if prefs.hotkeys}<span class="muted">Ctrl+{i + 1}</span>{/if}
          </div>
          {#if r.saved.updatedForPatch}
            <p class="updated" data-testid="updated-note">
              {r.saved.patchChanged ? `Updated for patch ${r.saved.updatedForPatch}` : "Updated for new data"}
            </p>
          {/if}
          {#if !r.built}
            <p class="muted">This item type or build is not in the current data.</p>
          {:else}
            <p class="muted">{r.built.length} / {MAX_SEARCH_LENGTH} characters{r.built.status === "over" ? " · too long, open it to fix" : ""}</p>
          {/if}
          <div class="actions">
            <button type="button" onclick={() => open(r.saved)}>Open</button>
            <button
              type="button"
              disabled={!r.built || r.built.length === 0 || r.built.status === "over"}
              onclick={() => void copy(r.built!.search, r.saved.id)}>Copy</button
            >
            <button type="button" onclick={() => void savePrefs((p) => ({ ...p, searches: removeSaved(p.searches, r.saved.id) }))}>Delete</button>
          </div>
        </li>
      {/each}
    </ul>

    <h3>In game</h3>
    <label class="inline">
      <input
        type="checkbox"
        checked={prefs.overlayList}
        data-testid="overlay-list"
        onchange={(e) => void savePrefs((p) => ({ ...p, overlayList: e.currentTarget.checked }))}
      />
      List the saved searches in the overlay panel ({bindingLabel($settingsStore.panel)}); click one to apply it
    </label>
    <label class="inline">
      <input
        type="checkbox"
        checked={prefs.hotkeys}
        data-testid="search-hotkeys"
        onchange={(e) => void savePrefs((p) => ({ ...p, hotkeys: e.currentTarget.checked }))}
      />
      Ctrl+1 to Ctrl+5 apply the saved searches in order (only while Path of Exile is in front)
    </label>
  </section>
{/if}

<p class="credit">
  Stash search fragments by <button type="button" class="link" onclick={() => void openPoere()}>poe.re</button>
</p>

<style>
  .note,
  .muted {
    color: var(--text-muted);
  }
  .muted {
    margin: 0;
    font-size: 12px;
  }
  .layout {
    display: flex;
    gap: 24px;
    align-items: flex-start;
    flex-wrap: wrap;
  }
  .panel {
    flex: 1 1 380px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 16px 20px;
    color: var(--text-2);
    display: flex;
    flex-direction: column;
    gap: 10px;
  }
  .saved {
    margin-top: 24px;
  }
  h2,
  h3 {
    margin: 0;
    font-size: 15px;
    color: var(--text);
  }
  .row {
    display: flex;
    gap: 16px;
    flex-wrap: wrap;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 4px;
    font-size: 12px;
    color: var(--text-muted);
  }
  label.inline,
  label.tick {
    flex-direction: row;
    align-items: center;
    gap: 8px;
    font-size: 14px;
    color: var(--text);
  }
  select,
  input[type="text"],
  textarea {
    background: var(--surface-input);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-control);
    padding: 6px 10px;
    font: inherit;
  }
  textarea {
    font-family: var(--font-mono);
    font-size: 12px;
    resize: vertical;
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
    padding: 8px 10px;
    border-radius: var(--radius-control);
    color: var(--text-faint);
  }
  .mods li.ticked {
    background: var(--highlight);
    color: var(--text);
  }
  .tier {
    font-weight: 700;
    color: var(--demand-tier);
  }
  .other {
    font-size: 11px;
    color: var(--text-muted);
  }
  fieldset {
    border: 1px solid var(--border);
    border-radius: var(--radius-control);
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  legend {
    font-size: 12px;
    color: var(--text-muted);
  }
  .counter {
    margin: 0;
    font-family: var(--font-mono);
    font-size: 13px;
  }
  .counter.amber {
    color: var(--price-check);
  }
  .counter.red {
    color: var(--danger);
  }
  .actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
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
  .fix {
    border: 1px solid var(--price-check-border);
    border-radius: var(--radius-control);
    padding: 10px 12px;
  }
  .fix p {
    margin: 0 0 8px;
  }
  .saved ul {
    list-style: none;
    margin: 0;
    padding: 0;
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .head {
    display: flex;
    gap: 12px;
    align-items: baseline;
  }
  .updated {
    margin: 4px 0;
    font-size: 12px;
    color: var(--price-check);
  }
  .feedback {
    margin: 0;
    min-height: 1em;
    font-size: 12px;
    color: var(--text-muted);
  }
  .credit {
    margin-top: 24px;
    color: var(--text-muted);
    font-size: 12px;
  }
  .link {
    border: none;
    padding: 0;
    color: var(--accent);
    text-decoration: underline;
  }
</style>
