import type { LoadedSnapshot } from "../snapshot/loader";

// What Data and settings says about the game data and the verdicts. Pure.

export interface DataRow {
  label: string;
  value: string;
}

const num = (n: number) => new Intl.NumberFormat("en-US").format(n);

/** League, crawl date, accounts, characters, ladder coverage, game patch: the numbers behind every verdict. */
export function dataRows(snap: LoadedSnapshot | null): DataRow[] {
  if (!snap) return [];
  const { daily, freshness } = snap;
  const f = daily.freshness;
  const rows: DataRow[] = [
    { label: "League", value: daily.league },
    { label: "Ladder data from", value: `${daily.crawl_date} (${freshness.age_days === 0 ? "today" : freshness.age_days === 1 ? "1 day ago" : `${freshness.age_days} days ago`})` },
    { label: "Accounts", value: num(f.accounts_used) },
    { label: "Characters", value: num(f.characters_used) },
  ];
  if (typeof f.ladder_coverage === "number") rows.push({ label: "Ladder coverage", value: `${Math.round(f.ladder_coverage * 100)} %` });
  rows.push({ label: "Game patch", value: freshness.game_patch });
  if (freshness.source === "cache") rows.push({ label: "Copy", value: "Saved on this computer" });
  return rows;
}

export interface VerdictStatus {
  validated: boolean;
  text: string;
}

/** While `validated` is false the app never shows KEEP (the scoring caps it at PRICE CHECK). */
export function verdictStatus(snap: LoadedSnapshot | null): VerdictStatus {
  if (!snap) return { validated: false, text: "No data yet, so no verdicts." };
  const classes = Object.keys(snap.daily.params?.thresholds?.by_item_class ?? {}).length;
  return snap.daily.validated
    ? {
        validated: true,
        text: `Verdicts are validated for ${classes} item ${classes === 1 ? "class" : "classes"}.`,
      }
    : { validated: false, text: "Verdicts not validated yet. KEEP is never shown until validation." };
}

/** "Checked 3 min ago" style line for the last update check. */
export function checkedLine(checkedAt: string | null, now: Date): string {
  if (!checkedAt) return "Not checked yet.";
  const t = Date.parse(checkedAt);
  if (!Number.isFinite(t)) return "";
  const min = Math.max(0, Math.floor((now.getTime() - t) / 60_000));
  const ago = min < 1 ? "just now" : min < 60 ? `${min} min ago` : min < 48 * 60 ? `${Math.floor(min / 60)} h ago` : `${Math.floor(min / 1440)} days ago`;
  return `Checked ${ago}.`;
}

export const GGG_DISCLAIMER = "This product isn't affiliated with or endorsed by Grinding Gear Games in any way.";
