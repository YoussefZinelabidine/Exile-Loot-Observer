import type { LoadedSnapshot } from "../snapshot/loader";

export interface DataStatus {
  text: string;
  sub: string;
  tone: "ok" | "amber" | "red" | "none";
}

/**
 * Sidebar status: "<league> · updated N h ago" from the daily file's built_at. The tone follows the crawl date
 * (schema: stale_after_days counts from crawl_date): amber past the limit, red past twice the limit.
 */
export function dataStatus(snap: LoadedSnapshot | null, now: Date): DataStatus {
  if (!snap) return { text: "", sub: "", tone: "none" };
  const built = Date.parse(snap.daily.built_at);
  const hours = Number.isFinite(built) ? Math.max(0, Math.floor((now.getTime() - built) / 3_600_000)) : null;
  const ago = hours === null ? "" : hours < 48 ? `${hours} h ago` : `${Math.floor(hours / 24)} days ago`;
  const crawl = Date.parse(snap.daily.crawl_date + "T00:00:00Z");
  const days = Number.isFinite(crawl) ? Math.max(0, (now.getTime() - crawl) / 86_400_000) : null;
  const limit = snap.daily.params?.stale_after_days ?? 3;
  const tone = days === null ? "ok" : days > limit * 2 ? "red" : days > limit ? "amber" : "ok";
  const chars = snap.daily.freshness?.characters_used;
  return {
    text: `${snap.daily.league}${ago ? ` · updated ${ago}` : ""}`,
    sub: chars ? `${new Intl.NumberFormat("en-US").format(chars)} characters` : "",
    tone,
  };
}
