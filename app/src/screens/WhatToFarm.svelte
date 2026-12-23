<script lang="ts">
  import { baseOptions, buildOptions, classOptions, defaultClass, farmView } from "../lib/farm";
  import { loadDevFixtures, snapshotSource } from "../lib/snapshot/source";

  let itemClass = $state("");
  let base = $state("");
  let buildId = $state("");

  const snap = $derived($snapshotSource);
  const classes = $derived(classOptions(snap?.patch));
  // Falls back to the default class until the player chooses one.
  const activeClass = $derived(classes.some((c) => c.id === itemClass) ? itemClass : defaultClass(classes));
  const bases = $derived(baseOptions(snap?.patch, activeClass));
  const activeBase = $derived(bases.includes(base) ? base : "");
  const builds = $derived(buildOptions(snap?.daily));
  const activeBuild = $derived(builds.some((b) => b.id === buildId) ? buildId : "");
  const view = $derived(farmView(snap?.patch, snap?.daily, { itemClass: activeClass, base: activeBase, buildId: activeBuild }));
  const classLabel = $derived(classes.find((c) => c.id === activeClass)?.label ?? activeClass);
  const LIMIT = 30;
  let showAll = $state(false);
  $effect(() => {
    void [activeClass, activeBase, activeBuild];
    showAll = false;
  });
  const shownRows = $derived(showAll ? view.rows : view.rows.slice(0, LIMIT));
  const showDevButton = import.meta.env.DEV;
  const fmt = new Intl.NumberFormat("en-US");
</script>

<h1>What to farm</h1>
<p class="note">The mods ladder players wear far more often than they naturally roll, weighted by how many players run each build.</p>

{#if !snap}
  <section class="empty" data-testid="empty-no-snapshot">
    <h2>No data yet</h2>
    <p>ELO has not loaded its game data. Open Data and settings to download it.</p>
    {#if showDevButton}
      <button type="button" onclick={() => void loadDevFixtures()}>Load test data (development only)</button>
    {/if}
  </section>
{:else}
  <div class="filters">
    <label>Item type
      <select data-testid="select-class" value={activeClass} onchange={(e) => ((itemClass = e.currentTarget.value), (base = ""))}>
        {#each classes as c (c.id)}
          <option value={c.id}>{c.label}{c.scored ? "" : " (not scored)"}</option>
        {/each}
      </select>
    </label>
    <label>Base
      <select data-testid="select-base" value={activeBase} onchange={(e) => (base = e.currentTarget.value)}>
        <option value="">Any base</option>
        {#each bases as b (b)}
          <option value={b}>{b}</option>
        {/each}
      </select>
    </label>
    <label>Build
      <select data-testid="select-build" value={activeBuild} onchange={(e) => (buildId = e.currentTarget.value)}>
        {#each builds as b (b.id)}
          <option value={b.id}>{b.label}{b.low_data ? " (low data)" : ""}</option>
        {/each}
      </select>
    </label>
  </div>

  {#if view.empty === "not_scored"}
    <section class="empty" data-testid="empty-not-scored">
      <h2>{classLabel} is not scored</h2>
      <p>ELO does not rank mods for this item type, so there is nothing to farm here yet.</p>
    </section>
  {:else if view.empty === "no_data"}
    <section class="empty" data-testid="empty-no-data">
      <h2>No data for this filter</h2>
      <p>Not enough players wear {classLabel.toLowerCase()} in this build{activeBase ? ` with the ${activeBase} base` : ""}. Try All builds{activeBase ? " or Any base" : ""}.</p>
    </section>
  {:else}
    {#if view.low_data}
      <p class="lowdata" data-testid="low-data">Low data: few players in this build wear {classLabel.toLowerCase()}, so treat this ranking with care.</p>
    {/if}
    <div class="table-wrap">
      <table>
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">Mod</th>
            <th scope="col">Tier</th>
            <th scope="col">On worn {classLabel.toLowerCase()}</th>
            <th scope="col">Top build</th>
          </tr>
        </thead>
        <tbody>
          {#each shownRows as r (r.stat_id)}
            <tr data-testid="farm-row">
              <td>{r.rank}</td>
              <td>{r.text}</td>
              <td class="tier" data-tier={r.tier ?? ""}>{r.tier ?? "–"}</td>
              <td>
                <span class="bar" aria-hidden="true"><span class="fill" style:width="{Math.round(r.share * 100)}%"></span></span>
                <span class="pct">{Math.round(r.share * 100)}%</span>
              </td>
              <td>{r.top_build}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
    {#if view.rows.length > LIMIT}
      <button type="button" class="toggle" data-testid="toggle-all" onclick={() => (showAll = !showAll)}>
        {showAll ? `Show top ${LIMIT} only` : `Show all ${view.rows.length} mods`}
      </button>
    {/if}
  {/if}

  <p class="foot" data-testid="sample-line">
    {#if view.sample_size !== null}Based on {fmt.format(Math.round(view.sample_size))} players wearing {classLabel.toLowerCase()}{/if}
    {#if view.sample_size !== null && view.crawl_date} · {/if}
    {#if view.crawl_date}crawled {view.crawl_date}{/if}
  </p>
{/if}

<style>
  .note {
    color: var(--text-muted);
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: 16px;
    margin: 16px 0;
  }
  label {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12px;
    color: var(--text-muted);
    min-width: 200px;
  }
  select {
    min-height: 44px;
    padding: 0 12px;
    color: var(--text);
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-control);
    font: inherit;
  }
  .table-wrap {
    overflow-x: auto;
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    background: var(--surface);
  }
  table {
    width: 100%;
    min-width: 640px;
    border-collapse: collapse;
  }
  th {
    text-align: left;
    color: var(--text-muted);
    font-size: 12px;
    font-weight: 600;
    padding: 14px 16px;
  }
  td {
    padding: 12px 16px;
    border-top: 1px solid var(--border);
  }
  .bar {
    display: inline-block;
    width: 120px;
    height: 8px;
    background: var(--border);
    border-radius: 4px;
    vertical-align: middle;
    margin-right: 8px;
    overflow: hidden;
  }
  .fill {
    display: block;
    height: 100%;
    background: #9cc3ff;
  }
  .tier {
    font-weight: 700;
    color: var(--demand-tier);
  }
  .empty {
    max-width: 520px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--radius-panel);
    padding: 20px;
  }
  .empty p {
    color: var(--text-2);
  }
  .lowdata {
    color: var(--price-check);
    margin: 0 0 12px;
  }
  .toggle {
    margin-top: 12px;
    font: inherit;
    color: var(--text);
    background: transparent;
    border: 1px solid var(--border-strong);
    border-radius: var(--radius-control);
    padding: 6px 12px;
    cursor: pointer;
  }
  .foot {
    color: var(--text-muted);
    font-size: 12px;
    margin-top: 12px;
  }
</style>
