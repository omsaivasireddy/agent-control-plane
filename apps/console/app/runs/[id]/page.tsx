import Link from "next/link";
import { notFound } from "next/navigation";

import { ErrorPanel } from "@/components/ErrorPanel";
import { JsonBlock } from "@/components/JsonBlock";
import { PageHeader } from "@/components/PageHeader";
import { ProgressBar } from "@/components/ProgressBar";
import { StateBadge } from "@/components/StateBadge";
import { ApiError, getAction, getRun } from "@/lib/api";
import {
  formatDateTime,
  formatMoneyMicros,
  formatNumber,
  shortId,
} from "@/lib/format";
import type { ActionDetail, RunDetail, RunStep } from "@/lib/types";

export const dynamic = "force-dynamic";

interface StepView {
  step: RunStep;
  action: ActionDetail | null;
}

async function loadStep(step: RunStep): Promise<StepView> {
  if (!step.action_id) {
    return { step, action: null };
  }
  try {
    return { step, action: await getAction(step.action_id) };
  } catch {
    return { step, action: null };
  }
}

export default async function RunPage({
  params,
}: {
  params: Promise<{ id: string }>;
}) {
  const { id } = await params;

  let run: RunDetail | null = null;
  let error: unknown = null;
  try {
    run = await getRun(id);
  } catch (cause) {
    if (cause instanceof ApiError && cause.status === 404) {
      notFound();
    }
    error = cause;
  }

  if (!run) {
    return <ErrorPanel error={error} />;
  }

  const views = await Promise.all(run.steps.map(loadStep));

  return (
    <>
      <PageHeader
        eyebrow="Run timeline"
        title={`Run ${shortId(run.id)}`}
        description="Steps advance through the same ledger, policy and approvals as a standalone action."
        actions={
          <Link href="/runs" className="button button--ghost">
            ← All runs
          </Link>
        }
      />

      <div className="grid grid--2">
        <section className="panel">
          <div className="panel__head">
            <h2>Checkpoint</h2>
            <StateBadge state={run.status} />
          </div>
          <dl className="facts">
            <div>
              <dt>Run</dt>
              <dd className="mono">{run.id}</dd>
            </div>
            <div>
              <dt>Steps</dt>
              <dd className="mono">
                {run.next_step} of {run.total_steps} checkpointed
              </dd>
            </div>
            <div>
              <dt>Created</dt>
              <dd>{formatDateTime(run.created_at)}</dd>
            </div>
            <div>
              <dt>Updated</dt>
              <dd>{formatDateTime(run.updated_at)}</dd>
            </div>
            {run.source_run_id ? (
              <div>
                <dt>Replay of</dt>
                <dd>
                  <Link href={`/runs/${run.source_run_id}`} className="mono link">
                    {shortId(run.source_run_id)}
                  </Link>
                </dd>
              </div>
            ) : null}
            {run.error ? (
              <div>
                <dt>Error</dt>
                <dd className="danger-text">{run.error}</dd>
              </div>
            ) : null}
          </dl>
        </section>

        <section className="panel">
          <div className="panel__head">
            <h2>Run budget</h2>
          </div>
          {run.budget ? (
            <div className="stack">
              <ProgressBar
                label="Spend"
                used={run.budget.spent_micros}
                limit={run.budget.limit_micros}
                formatValue={formatMoneyMicros}
              />
              <ProgressBar
                label="Actions"
                used={run.budget.spent_actions}
                limit={run.budget.limit_actions}
                formatValue={formatNumber}
              />
            </div>
          ) : (
            <p className="muted">
              No run-level budget. Tenant ceilings still gate every step before it executes.
            </p>
          )}
          {run.status === "waiting_approval" ? (
            <div className="callout">
              A step is waiting for approval.{" "}
              <Link href="/approvals" className="link">
                Open the queue →
              </Link>
            </div>
          ) : null}
        </section>
      </div>

      <section className="panel">
        <div className="panel__head">
          <div>
            <h2>Steps</h2>
            <p className="muted">
              Ordered checkpoint. A step left running is reported as unknown, never replayed
              automatically.
            </p>
          </div>
        </div>

        <ol className="timeline">
          {views.map(({ step, action }) => {
            const state = action?.state ?? step.state;
            return (
              <li className="timeline__item" key={step.index}>
                <div className={`timeline__dot timeline__dot--${state ?? "none"}`}>
                  {step.index + 1}
                </div>
                <article className="timeline__card">
                  <header className="timeline__head">
                    <div>
                      <h3>
                        <code>{step.tool}</code>
                      </h3>
                      <div className="muted mono">
                        action {step.action_id ? shortId(step.action_id) : "not created"}
                      </div>
                    </div>
                    <StateBadge state={state} />
                  </header>

                  {action ? (
                    <div className="timeline__meta">
                      <span>
                        policy <code>{action.policy_mode ?? "unknown"}</code>
                      </span>
                      {action.policy_reason ? (
                        <span className="muted">{action.policy_reason}</span>
                      ) : null}
                    </div>
                  ) : null}

                  {action?.error ? (
                    <p className="danger-text">{action.error}</p>
                  ) : null}

                  <details className="disclosure">
                    <summary>Arguments</summary>
                    <JsonBlock value={action?.args ?? null} />
                  </details>
                  {action?.result ? (
                    <details className="disclosure">
                      <summary>Result</summary>
                      <JsonBlock value={action.result} />
                    </details>
                  ) : null}
                </article>
              </li>
            );
          })}
        </ol>
      </section>
    </>
  );
}
