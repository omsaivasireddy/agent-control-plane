import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { emptyUsage, getDailyUsage } from "@/lib/usage";

vi.mock("@/lib/api", () => ({
  getUsage: vi.fn(),
}));

import { getUsage } from "@/lib/api";

const getUsageMock = vi.mocked(getUsage);

describe("getDailyUsage", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-05T12:34:56Z"));
    getUsageMock.mockReset();
    getUsageMock.mockResolvedValue(emptyUsage());
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("requests one UTC day per bar, ending with today", async () => {
    const days = await getDailyUsage(3);

    expect(days.map((day) => day.date)).toEqual([
      "2026-12-03",
      "2026-12-04",
      "2026-12-05",
    ]);
    expect(getUsageMock).toHaveBeenCalledTimes(3);
    expect(getUsageMock).toHaveBeenNthCalledWith(1, {
      since: "2026-12-03T00:00:00.000Z",
      until: "2026-12-04T00:00:00.000Z",
    });
    expect(getUsageMock).toHaveBeenNthCalledWith(3, {
      since: "2026-12-05T00:00:00.000Z",
      until: "2026-12-06T00:00:00.000Z",
    });
  });

  it("keeps each window's response attached to its date", async () => {
    getUsageMock
      .mockResolvedValueOnce({ ...emptyUsage(), calls: 1 })
      .mockResolvedValueOnce({ ...emptyUsage(), calls: 2 });

    const days = await getDailyUsage(2);

    expect(days.map((day) => [day.date, day.calls])).toEqual([
      ["2026-12-04", 1],
      ["2026-12-05", 2],
    ]);
  });
});

describe("emptyUsage", () => {
  it("is an all-zero summary so a quiet day still renders a bar", () => {
    expect(emptyUsage()).toEqual({
      calls: 0,
      cached_calls: 0,
      cache_hit_rate: 0,
      input_tokens: 0,
      output_tokens: 0,
      cost_micros: 0,
      unpriced_calls: 0,
      saved_cost_micros: 0,
    });
  });
});
