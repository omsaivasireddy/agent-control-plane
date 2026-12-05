import { describe, expect, it } from "vitest";

import {
  formatDate,
  formatDateTime,
  formatMoneyMicros,
  formatNumber,
  formatPercent,
  formatState,
  shortId,
} from "@/lib/format";

describe("formatMoneyMicros", () => {
  it("converts micro-USD to a precise dollar amount", () => {
    expect(formatMoneyMicros(1_000_000)).toBe("$1.00");
    expect(formatMoneyMicros(100)).toBe("$0.0001");
    expect(formatMoneyMicros(0)).toBe("$0.00");
  });
});

describe("formatPercent", () => {
  it("treats the API value as a 0..1 ratio", () => {
    expect(formatPercent(0.9902)).toBe("99%");
    expect(formatPercent(0.5)).toBe("50%");
    expect(formatPercent(Number.NaN)).toBe("0%");
  });
});

describe("formatNumber", () => {
  it("uses compact notation for large counters", () => {
    expect(formatNumber(1_500)).toBe("1.5K");
  });
});

describe("timestamps", () => {
  const iso = "2026-12-04T11:35:00Z";

  it("renders dates in UTC on server and browser", () => {
    expect(formatDateTime(iso)).toContain("Dec 4, 2026");
    expect(formatDateTime(iso)).toContain("UTC");
    expect(formatDate(iso)).toBe("Dec 4");
  });

  it("passes malformed values through instead of inventing a date", () => {
    expect(formatDateTime("not-a-date")).toBe("not-a-date");
  });
});

describe("labels", () => {
  it("formats state names for humans", () => {
    expect(formatState("waiting_approval")).toBe("Waiting Approval");
    expect(formatState(null)).toBe("Not started");
  });

  it("shortens ids to a stable prefix", () => {
    expect(shortId("11111111-2222-3333-4444-555555555555")).toBe("11111111");
  });
});
