import type { UsageSummary } from "./types";

export interface BarDatum {
  label: string;
  value: number;
  secondaryValue?: number;
}

export interface BarPoint extends BarDatum {
  primaryPercent: number;
  secondaryPercent: number;
}

/**
 * Turn arbitrary values into percentages of the tallest bar. Kept separate from the React
 * component so the scale is testable without a DOM.
 */
export function barSeries(data: BarDatum[]): BarPoint[] {
  const max = data.reduce(
    (peak, datum) => Math.max(peak, datum.value, datum.secondaryValue ?? 0),
    0,
  );
  return data.map((datum) => ({
    ...datum,
    primaryPercent: max > 0 ? (datum.value / max) * 100 : 0,
    secondaryPercent:
      max > 0 ? ((datum.secondaryValue ?? 0) / max) * 100 : 0,
  }));
}

export interface DonutSegment {
  label: string;
  value: number;
  color: string;
}

export interface DonutSlice extends DonutSegment {
  percent: number;
}

export function shareOfTotal(value: number, total: number): number {
  return total > 0 ? value / total : 0;
}

export function cacheSegments(usage: UsageSummary): DonutSlice[] {
  const misses = Math.max(usage.calls - usage.cached_calls, 0);
  const total = usage.calls;
  return [
    {
      label: "Cache hits",
      value: usage.cached_calls,
      color: "var(--accent)",
      percent: shareOfTotal(usage.cached_calls, total) * 100,
    },
    {
      label: "Provider calls",
      value: misses,
      color: "var(--accent-2)",
      percent: shareOfTotal(misses, total) * 100,
    },
  ];
}

export function limitPercent(spent: number, limit: number | null): number | null {
  if (limit === null || limit <= 0) {
    return null;
  }
  return Math.min(Math.max((spent / limit) * 100, 0), 100);
}

export function dailyDateLabel(isoDate: string): string {
  const parsed = new Date(`${isoDate}T00:00:00Z`);
  return new Intl.DateTimeFormat("en-US", {
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(parsed);
}
