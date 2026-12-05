import Link from "next/link";

import { BarChart } from "@/components/BarChart";
import { EmptyState } from "@/components/EmptyState";
import { ErrorPanel } from "@/components/ErrorPanel";
import { PageHeader } from "@/components/PageHeader";
import { ProgressBar } from "@/components/ProgressBar";
import { StateBadge } from "@/components/StateBadge";
import { StatCard } from "@/components/StatCard";
import { getBudget, getUsage, listActions, listRuns } from "@/lib/api";
import { dailyDateLabel } from "@/lib/charts";
import {
  formatDateTime,
  formatMoneyMicros,
  formatNumber,
  formatPercent,
  shortId,
} from "@/lib/format";
import { getDailyUsage, type DailyUsage } from "@/lib/usage";
import type { ActionList, Budget, RunList, UsageSummary } from "@/lib/types";

export const dynamic = "force-dynamic";

interface Overview {
  usage: UsageSummary;
  budget: Budget;
  runs: RunList;
  pending: ActionList;
  daily: DailyUsage[];
}

export default async function OverviewPage() {
  let data: Overview | null = null;
  let error: unknown = null;

  try {
    const [usage, budget, runs, pending, daily] = await Promise.all([
      getUsage(),
      getBudget(),
      listRuns({ limit: 6 }),
      listActions({ state: "pending", limit: 5 }),
      getDailyUsage(7),
    ]);
    data = { usage, budget, runs, pending, daily };
  } catch (cause) {
    error = cause;
  }

  if (!data) {
    return <ErrorPanel error={error} />;
  }

  const { usage, budget, runs, pending, daily } = data;
  const costSeries = daily.map((day) => ({
    label: dailyDateLabel(day.date),
    value: day.cost_micros,
    secondaryValue: day.saved_cost_micros,
  }));

  return (
      <>
        <PageHeader
          eyebrow="Overview"
          title="The control plane at a glance"
          description="Every number is tenant-scoped and comes from the same API your agents use."
        />

        <div className="stats">
          <StatCard
            label="Spend (all time)"
            value={formatMoneyMicros(budget.spent_micros)}
            hint={`${formatNumber(budget.spent_actions)} actions executed`}
            tone="accent"
          />
          <StatCard
            label="Waiting for approval"
            value={pending.next_cursor ? "5+" : pending.items.length}
            hint={pending.next_cursor ? "5+ in the queue" : "Nothing is auto-approved past policy"}
            tone={pending.items.length > 0 ? "warn" : "default"}
          />
          <StatCard
            label="Gateway calls"
            value={formatNumber(usage.calls)}
            hint={`${formatNumber(usage.cached_calls)} cache hits`}
          />
          <StatCard
            label="Cache hit rate"
            value={formatPercent(usage.cache_hit_rate)}
            hint={`${formatMoneyMicros(usage.saved_cost_micros)} saved`}
            tone="good"
          />
        </div>

        <div className="grid grid--2">
          <section className="panel">
            <div className="panel__head">
              <div>
                <h2>Gateway cost, last 7 days</h2>
                <p className="muted">Actual spend against the cost a cache hit avoided.</p>
              </div>
            </div>
            <BarChart
              data={costSeries}
              label="Actual cost"
              secondaryLabel="Saved"
              formatValue={formatMoneyMicros}
            />
          </section>

          <section className="panel">
            <div className="panel__head">
              <div>
                <h2>Budget</h2>
                <p className="muted">Spend and executed-action ceilings for this tenant.</p>
              </div>
            </div>
            <div className="stack">
              <ProgressBar
                label="Spend"
                used={budget.spent_micros}
                limit={budget.limit_micros}
                formatValue={formatMoneyMicros}
              />
              <ProgressBar
                label="Actions"
                used={budget.spent_actions}
                limit={budget.limit_actions}
                formatValue={formatNumber}
              />
            </div>
            <div className="panel__foot">
              <Link href="/usage" className="link">
                Open usage &amp; cost →
              </Link>
            </div>
          </section>
        </div>

        <div className="grid grid--2">
          <section className="panel">
            <div className="panel__head">
              <div>
                <h2>Recent runs</h2>
                <p className="muted">Checkpointed plans, newest first.</p>
              </div>
              <Link href="/runs" className="link">
                All runs →
              </Link>
            </div>
            {runs.items.length === 0 ? (
              <EmptyState
                title="No runs yet"
                hint="POST /v1/runs with an Idempotency-Key to create a durable plan."
              />
            ) : (
              <table className="table">
                <thead>
                  <tr>
                    <th>Run</th>
                    <th>Status</th>
                    <th>Steps</th>
                    <th>Created</th>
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
                      <td className="muted">{formatDateTime(run.created_at)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          <section className="panel">
            <div className="panel__head">
              <div>
                <h2>Approval queue</h2>
                <p className="muted">Actions policy parked for a human.</p>
              </div>
              <Link href="/approvals" className="link">
                Review all →
              </Link>
            </div>
            {pending.items.length === 0 ? (
              <EmptyState
                title="The queue is clear"
                hint="Anything that needs a decision will appear here."
              />
            ) : (
              <ul className="mini-list">
                {pending.items.map((action) => (
                  <li key={action.id}>
                    <div>
                      <div className="mini-list__title">
                        <code>{action.tool}</code>
                        <StateBadge state={action.state} />
                      </div>
                      <div className="muted mono">{shortId(action.id)}</div>
                    </div>
                    <div className="muted">{formatDateTime(action.created_at)}</div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </div>
      </>
    );
}
