import { describe, expect, it } from "vitest";

import {
  barSeries,
  cacheSegments,
  dailyDateLabel,
  limitPercent,
  shareOfTotal,
} from "@/lib/charts";
import type { UsageSummary } from "@/lib/types";

const usage: UsageSummary = {
  calls: 100,
  cached_calls: 80,
  cache_hit_rate: 0.8,
  input_tokens: 1200,
  output_tokens: 300,
  cost_micros: 2500,
  unpriced_calls: 0,
  saved_cost_micros: 9000,
};

describe("barSeries", () => {
  it("scales primary and secondary values against the tallest bar", () => {
    const points = barSeries([
      { label: "A", value: 10, secondaryValue: 20 },
      { label: "B", value: 5 },
    ]);
    expect(points[0].primaryPercent).toBe(50);
    expect(points[0].secondaryPercent).toBe(100);
    expect(points[1].primaryPercent).toBe(25);
    expect(points[1].secondaryPercent).toBe(0);
  });

  it("returns zero heights instead of dividing by zero", () => {
    const points = barSeries([{ label: "A", value: 0 }]);
    expect(points[0].primaryPercent).toBe(0);
  });
});

describe("cacheSegments", () => {
  it("splits calls into hits and provider calls", () => {
    const segments = cacheSegments(usage);
    expect(segments.map((segment) => segment.value)).toEqual([80, 20]);
    expect(segments[0].percent).toBe(80);
    expect(segments[1].percent).toBe(20);
  });

  it("never reports negative misses if the API data is odd", () => {
    const segments = cacheSegments({ ...usage, calls: 2, cached_calls: 5 });
    expect(segments[1].value).toBe(0);
  });
});

describe("limits and shares", () => {
  it("caps a progress bar at 100%", () => {
    expect(limitPercent(150, 100)).toBe(100);
    expect(limitPercent(-5, 100)).toBe(0);
  });

  it("treats a missing or zero ceiling as unlimited", () => {
    expect(limitPercent(10, null)).toBeNull();
    expect(limitPercent(10, 0)).toBeNull();
  });

  it("returns zero share for an empty total", () => {
    expect(shareOfTotal(5, 0)).toBe(0);
    expect(shareOfTotal(5, 10)).toBe(0.5);
  });
});

describe("dailyDateLabel", () => {
  it("labels a UTC day for the chart axis", () => {
    expect(dailyDateLabel("2026-12-04")).toBe("Dec 4");
  });
});
