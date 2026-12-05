import { getUsage } from "./api";
import type { UsageSummary } from "./types";

export interface DailyUsage extends UsageSummary {
  date: string;
}

/**
 * The API summarizes one window at a time. Fetching one UTC day per window gives the console a
 * cost series without adding an endpoint or a second aggregation path on the server.
 */
export async function getDailyUsage(days = 14): Promise<DailyUsage[]> {
  const now = new Date();
  const endOfToday = Date.UTC(
    now.getUTCFullYear(),
    now.getUTCMonth(),
    now.getUTCDate() + 1,
  );
  const dayMs = 86_400_000;
  const windows = Array.from({ length: days }, (_, index) => {
    const start = endOfToday - (days - index) * dayMs;
    return {
      date: new Date(start).toISOString().slice(0, 10),
      since: new Date(start).toISOString(),
      until: new Date(start + dayMs).toISOString(),
    };
  });

  const results = await Promise.all(
    windows.map((window) => getUsage({ since: window.since, until: window.until })),
  );

  return windows.map((window, index) => ({
    date: window.date,
    ...results[index],
  }));
}

export function emptyUsage(): UsageSummary {
  return {
    calls: 0,
    cached_calls: 0,
    cache_hit_rate: 0,
    input_tokens: 0,
    output_tokens: 0,
    cost_micros: 0,
    unpriced_calls: 0,
    saved_cost_micros: 0,
  };
}
