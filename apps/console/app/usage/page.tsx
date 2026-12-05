import { BarChart } from "@/components/BarChart";
import { Donut } from "@/components/Donut";
import { ErrorPanel } from "@/components/ErrorPanel";
import { PageHeader } from "@/components/PageHeader";
import { ProgressBar } from "@/components/ProgressBar";
import { StatCard } from "@/components/StatCard";
import { getBudget, getUsage } from "@/lib/api";
import { cacheSegments, dailyDateLabel } from "@/lib/charts";
import {
  formatMoneyMicros,
  formatNumber,
  formatPercent,
} from "@/lib/format";
import { getDailyUsage, type DailyUsage } from "@/lib/usage";
import type { Budget, UsageSummary } from "@/lib/types";

export const dynamic = "force-dynamic";

interface UsageView {
  usage: UsageSummary;
  budget: Budget;
  daily: DailyUsage[];
}

export default async function UsagePage() {
  let data: UsageView | null = null;
  let error: unknown = null;
  try {
    const [usage, budget, daily] = await Promise.all([
      getUsage(),
      getBudget(),
      getDailyUsage(14),
    ]);
    data = { usage, budget, daily };
  } catch (cause) {
    error = cause;
  }

  if (!data) {
    return <ErrorPanel error={error} />;
  }

  const { usage, budget, daily } = data;

  const costSeries = daily.map((day) => ({
    label: dailyDateLabel(day.date),
    value: day.cost_micros,
    secondaryValue: day.saved_cost_micros,
  }));
  const tokenSeries = [
    { label: "Input", value: usage.input_tokens },
    { label: "Output", value: usage.output_tokens },
  ];

  return (
      <>
        <PageHeader
          eyebrow="Gateway metering"
          title="Usage & cost"
          description="Token counts, actual spend, unpriced calls and the cost a tenant-scoped cache avoided."
        />

        <div className="stats stats--wide">
          <StatCard
            label="Model calls"
            value={formatNumber(usage.calls)}
            hint={`${formatNumber(usage.cached_calls)} served from cache`}
          />
          <StatCard
            label="Actual cost"
            value={formatMoneyMicros(usage.cost_micros)}
            hint={`${formatNumber(usage.unpriced_calls)} unpriced calls`}
            tone="accent"
          />
          <StatCard
            label="Cost saved"
            value={formatMoneyMicros(usage.saved_cost_micros)}
            hint={`${formatPercent(usage.cache_hit_rate)} cache hit rate`}
            tone="good"
          />
          <StatCard
            label="Tokens"
            value={formatNumber(usage.input_tokens + usage.output_tokens)}
            hint={`${formatNumber(usage.input_tokens)} in / ${formatNumber(usage.output_tokens)} out`}
          />
        </div>

        {usage.unpriced_calls > 0 ? (
          <div className="banner banner--warn" role="status">
            {formatNumber(usage.unpriced_calls)} calls used a model with no configured price.
            Their cost is unknown, not zero.
          </div>
        ) : null}

        <section className="panel">
          <div className="panel__head">
            <div>
              <h2>Cost, last 14 days</h2>
              <p className="muted">
                One UTC-day window per bar. The secondary bar is the cost cache hits avoided.
              </p>
            </div>
          </div>
          <BarChart
            data={costSeries}
            label="Actual cost"
            secondaryLabel="Saved"
            formatValue={formatMoneyMicros}
            height={180}
          />
        </section>

        <div className="grid grid--3">
          <section className="panel">
            <div className="panel__head">
              <h2>Cache efficiency</h2>
            </div>
            <Donut
              segments={cacheSegments(usage)}
              centerLabel="hit rate"
              centerValue={formatPercent(usage.cache_hit_rate)}
              formatValue={formatNumber}
            />
          </section>

          <section className="panel">
            <div className="panel__head">
              <h2>Tokens</h2>
            </div>
            <BarChart
              data={tokenSeries}
              label="Tokens"
              formatValue={formatNumber}
              height={140}
            />
          </section>

          <section className="panel">
            <div className="panel__head">
              <h2>Tenant budget</h2>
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
          </section>
        </div>

        <section className="panel">
          <div className="panel__head">
            <div>
              <h2>Daily detail</h2>
              <p className="muted">
                Only the gateway writes these numbers; a cache hit records zero actual cost.
              </p>
            </div>
          </div>
          <table className="table">
            <thead>
              <tr>
                <th>Day (UTC)</th>
                <th>Calls</th>
                <th>Cached</th>
                <th>Input</th>
                <th>Output</th>
                <th>Actual</th>
                <th>Saved</th>
              </tr>
            </thead>
            <tbody>
              {[...daily].reverse().map((day) => (
                <tr key={day.date}>
                  <td>{day.date}</td>
                  <td className="mono">{formatNumber(day.calls)}</td>
                  <td className="mono">{formatNumber(day.cached_calls)}</td>
                  <td className="mono">{formatNumber(day.input_tokens)}</td>
                  <td className="mono">{formatNumber(day.output_tokens)}</td>
                  <td className="mono">{formatMoneyMicros(day.cost_micros)}</td>
                  <td className="mono">{formatMoneyMicros(day.saved_cost_micros)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      </>
    );
}
