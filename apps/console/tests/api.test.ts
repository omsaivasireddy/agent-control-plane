import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  decideAction,
  getRun,
  getUsage,
  listActions,
  listRuns,
} from "@/lib/api";
import { ConfigurationError } from "@/lib/config";

const fetchMock = vi.fn();

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
  } as Response;
}

function callUrl(call: number = 0): URL {
  return fetchMock.mock.calls[call][0] as URL;
}

function callInit(call: number = 0): RequestInit {
  return fetchMock.mock.calls[call][1] as RequestInit;
}

describe("apiFetch", () => {
  beforeEach(() => {
    fetchMock.mockReset();
    vi.stubGlobal("fetch", fetchMock);
    vi.stubEnv("ACP_API_URL", "http://api.test/");
    vi.stubEnv("ACP_API_KEY", "acp_secret");
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  });

  it("sends the bearer key and never caches a tenant read", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ calls: 1 }));

    const usage = await getUsage();

    expect(usage.calls).toBe(1);
    expect(callUrl().toString()).toBe("http://api.test/v1/usage");
    const init = callInit();
    expect((init.headers as Record<string, string>).Authorization).toBe(
      "Bearer acp_secret",
    );
    expect(init.cache).toBe("no-store");
  });

  it("passes usage windows as timezone-bearing query parameters", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ calls: 0 }));

    await getUsage({
      since: "2026-12-03T00:00:00.000Z",
      until: "2026-12-04T00:00:00.000Z",
    });

    const url = callUrl();
    expect(url.searchParams.get("since")).toBe("2026-12-03T00:00:00.000Z");
    expect(url.searchParams.get("until")).toBe("2026-12-04T00:00:00.000Z");
  });

  it("builds action list filters without empty parameters", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ items: [], next_cursor: null }));

    await listActions({ state: "pending", limit: 50 });

    const url = callUrl();
    expect(url.pathname).toBe("/v1/actions");
    expect(url.searchParams.get("state")).toBe("pending");
    expect(url.searchParams.get("limit")).toBe("50");
    expect(url.searchParams.has("cursor")).toBe(false);
  });

  it("builds run list filters", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ items: [], next_cursor: null }));

    await listRuns({ state: "running", cursor: "abc" });

    const url = callUrl();
    expect(url.pathname).toBe("/v1/runs");
    expect(url.searchParams.get("state")).toBe("running");
    expect(url.searchParams.get("cursor")).toBe("abc");
  });

  it("encodes ids in single-resource paths", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ id: "a/b" }));

    await getRun("a/b");

    expect(callUrl().pathname).toBe("/v1/runs/a%2Fb");
  });

  it("posts a decision bound to the reviewed digest", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ id: "1", state: "approved" }));

    await decideAction("action-id", "approve", "a".repeat(64), "looks right");

    const url = callUrl();
    expect(url.pathname).toBe("/v1/actions/action-id/approve");
    expect(callInit().method).toBe("POST");
    expect(JSON.parse(String(callInit().body))).toEqual({
      args_digest: "a".repeat(64),
      note: "looks right",
    });
  });

  it("turns an API error body into a typed error", async () => {
    fetchMock.mockResolvedValue(
      jsonResponse({ detail: "args digest does not match" }, 409),
    );

    await expect(
      decideAction("action-id", "approve", "a".repeat(64)),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      detail: "args digest does not match",
    });
  });

  it("refuses to send a request without a key", async () => {
    vi.stubEnv("ACP_API_KEY", " ");

    await expect(getUsage()).rejects.toBeInstanceOf(ConfigurationError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("keeps the status and detail for the error panel", async () => {
    fetchMock.mockResolvedValue(jsonResponse({ detail: "forbidden" }, 403));

    try {
      await getUsage();
      throw new Error("expected an ApiError");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect((error as ApiError).status).toBe(403);
    }
  });
});
