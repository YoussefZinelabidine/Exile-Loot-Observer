// DEVELOPMENT ONLY. Imported only through a dynamic import behind import.meta.env.DEV (see source.ts).
import daily from "../../../../shared/fixtures/snapshot/daily.json";
import patch from "../../../../shared/fixtures/snapshot/patch.json";
import type { LoadedSnapshot } from "./loader";
import type { DailyFile, PatchFile } from "./types";

export function devSnapshot(now: Date = new Date()): LoadedSnapshot {
  const d = daily as unknown as DailyFile;
  const p = patch as unknown as PatchFile;
  const crawl = Date.parse(d.crawl_date + "T00:00:00Z");
  return {
    patch: p,
    daily: d,
    freshness: {
      league: d.league,
      published_at: d.built_at,
      game_patch: p.game_patch,
      crawl_date: d.crawl_date,
      characters_used: d.freshness?.characters_used,
      age_days: Math.max(0, Math.floor((now.getTime() - crawl) / 86_400_000)),
      checked_at: now.toISOString(),
      source: "cache",
    },
  };
}
