import { apiBaseUrl, apiKey, ConfigurationError } from "./config";
import type {
  ActionDetail,
  ActionList,
  Budget,
  Principal,
  RunDetail,
  RunList,
  UsageRange,
  UsageSummary,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(`API returned ${status}: ${detail}`);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export function describeError(error: unknown): string {
  if (error instanceof ConfigurationError) {
    return error.message;
  }
  if (error instanceof ApiError) {
    if (error.status === 401) {
      return "The API rejected the console key (401). Check ACP_API_KEY.";
    }
    if (error.status === 403) {
      return `The console key lacks the role for this view (403): ${error.detail}`;
    }
    return error.message;
  }
  if (error instanceof Error) {
    return error.message;
  }
  return String(error);
}

interface RequestOptions {
  method?: "GET" | "POST" | "PUT";
  body?: unknown;
  query?: Record<string, string | number | undefined | null>;
}

export async function apiFetch<T>(
  path: string,
  options: RequestOptions = {},
): Promise<T> {
  const url = new URL(path.startsWith("/") ? path : `/${path}`, `${apiBaseUrl()}/`);
  for (const [name, value] of Object.entries(options.query ?? {})) {
    if (value !== undefined && value !== null && value !== "") {
      url.searchParams.set(name, String(value));
    }
  }

  const headers: Record<string, string> = {
    Authorization: `Bearer ${apiKey()}`,
    Accept: "application/json",
  };
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
  }

  const response = await fetch(url, {
    method: options.method ?? "GET",
    headers,
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
    cache: "no-store",
  });

  const text = await response.text();
  let payload: unknown = null;
  if (text) {
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      payload = text;
    }
  }

  if (!response.ok) {
    const detail =
      payload &&
      typeof payload === "object" &&
      "detail" in payload &&
      typeof (payload as { detail: unknown }).detail === "string"
        ? (payload as { detail: string }).detail
        : typeof payload === "string" && payload
          ? payload.slice(0, 500)
          : `HTTP ${response.status}`;
    throw new ApiError(response.status, detail);
  }

  return payload as T;
}

export function getPrincipal(): Promise<Principal> {
  return apiFetch<Principal>("/v1/me");
}

export function getBudget(): Promise<Budget> {
  return apiFetch<Budget>("/v1/budget");
}

export function getUsage(range: UsageRange = {}): Promise<UsageSummary> {
  return apiFetch<UsageSummary>("/v1/usage", {
    query: { since: range.since, until: range.until },
  });
}

export function listActions(params: {
  state?: string;
  runId?: string;
  cursor?: string;
  limit?: number;
} = {}): Promise<ActionList> {
  return apiFetch<ActionList>("/v1/actions", {
    query: {
      state: params.state,
      run_id: params.runId,
      cursor: params.cursor,
      limit: params.limit,
    },
  });
}

export function getAction(actionId: string): Promise<ActionDetail> {
  return apiFetch<ActionDetail>(`/v1/actions/${encodeURIComponent(actionId)}`);
}

export function listRuns(params: {
  state?: string;
  cursor?: string;
  limit?: number;
} = {}): Promise<RunList> {
  return apiFetch<RunList>("/v1/runs", {
    query: { state: params.state, cursor: params.cursor, limit: params.limit },
  });
}

export function getRun(runId: string): Promise<RunDetail> {
  return apiFetch<RunDetail>(`/v1/runs/${encodeURIComponent(runId)}`);
}

export function decideAction(
  actionId: string,
  decision: "approve" | "reject",
  argsDigest: string,
  note?: string,
): Promise<ActionDetail> {
  return apiFetch<ActionDetail>(
    `/v1/actions/${encodeURIComponent(actionId)}/${decision}`,
    {
      method: "POST",
      body: { args_digest: argsDigest, ...(note ? { note } : {}) },
    },
  );
}
