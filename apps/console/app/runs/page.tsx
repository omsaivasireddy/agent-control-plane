import Link from "next/link";

import { EmptyState } from "@/components/EmptyState";
import { ErrorPanel } from "@/components/ErrorPanel";
import { PageHeader } from "@/components/PageHeader";
import { Pagination } from "@/components/Pagination";
import { StateBadge } from "@/components/StateBadge";
import { listRuns } from "@/lib/api";
import { formatDateTime, shortId } from "@/lib/format";
import type { RunList } from "@/lib/types";

export const dynamic = "force-dynamic";

const STATES = [
  "running",
  "waiting_approval",
  "succeeded",
  "failed",
  "blocked",
  "unknown",
  "canceled",
];

function href(state: string, cursor?: string | null): string {
  const params = new URLSearchParams();
  if (state) {
    params.set("state", state);
  }
  if (cursor) {
    params.set("cursor", cursor);
  }
  const query = params.toString();
  return query ? `/runs?${query}` : "/runs";
}

export default async function RunsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const state = typeof params.state === "string" ? params.state : "";
  const cursor = typeof params.cursor === "string" ? params.cursor : undefined;

  let runs: RunList | null = null;
  let error: unknown = null;
  try {
    runs = await listRuns({
      state: state || undefined,
      cursor,
      limit: 25,
    });
  } catch (cause) {
    error = cause;
  }

  if (!runs) {
    return <ErrorPanel error={error} />;
  }

  return (
      <>
        <PageHeader
          eyebrow="Durable execution"
          title="Runs"
          description="A run is an ordered plan checkpointed in Postgres. Every step is a governed action."
        />

        <div className="filters" role="navigation" aria-label="Filter runs by status">
          <Link
            href={href("")}
            className={`chip ${state === "" ? "chip--active" : ""}`}
          >
            All
          </Link>
          {STATES.map((value) => (
            <Link
              key={value}
              href={href(value)}
              className={`chip ${state === value ? "chip--active" : ""}`}
            >
              {value.replaceAll("_", " ")}
            </Link>
          ))}
        </div>

        <section className="panel">
          {runs.items.length === 0 ? (
            <EmptyState
              title="No runs match this filter"
              hint="Create one with POST /v1/runs, or clear the filter."
            />
          ) : (
            <table className="table">
              <thead>
                <tr>
                  <th>Run</th>
                  <th>Status</th>
                  <th>Checkpoint</th>
                  <th>Source</th>
                  <th>Created</th>
                  <th aria-label="Open" />
                </tr>
              </thead>
              <tbody>
                {runs.items.map((run) => (
                  <tr key={run.id}>
                    <td>
                      <Link href={`/runs/${run.id}`} className="mono">
                        {shortId(run.id)}
                      </Link>
                    </td>
                    <td>
                      <StateBadge state={run.status} />
                    </td>
                    <td className="mono">
                      {run.next_step}/{run.total_steps}
                    </td>
                    <td>
                      {run.source_run_id ? (
                        <Link
                          href={`/runs/${run.source_run_id}`}
                          className="mono muted"
                        >
                          {shortId(run.source_run_id)}
                        </Link>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td className="muted">{formatDateTime(run.created_at)}</td>
                    <td className="right">
                      <Link href={`/runs/${run.id}`} className="link">
                        Timeline →
                      </Link>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <Pagination
          olderHref={href(state, runs.next_cursor)}
          newestHref={href(state)}
          hasOlder={Boolean(runs.next_cursor)}
        />
    </>
  );
}
