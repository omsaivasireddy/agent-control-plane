import { EmptyState } from "@/components/EmptyState";
import { ErrorPanel } from "@/components/ErrorPanel";
import { JsonBlock } from "@/components/JsonBlock";
import { PageHeader } from "@/components/PageHeader";
import { getAction, listActions } from "@/lib/api";
import { formatDateTime, shortId } from "@/lib/format";
import type { ActionDetail } from "@/lib/types";
import { decide } from "./actions";

export const dynamic = "force-dynamic";

async function loadDetail(actionId: string): Promise<ActionDetail | null> {
  try {
    return await getAction(actionId);
  } catch {
    return null;
  }
}

export default async function ApprovalsPage({
  searchParams,
}: {
  searchParams: Promise<Record<string, string | string[] | undefined>>;
}) {
  const params = await searchParams;
  const ok = typeof params.ok === "string" ? params.ok : "";
  const error = typeof params.error === "string" ? params.error : "";

  let queue: { details: ActionDetail[]; nextCursor: string | null } | null = null;
  let loadError: unknown = null;
  try {
    const pending = await listActions({ state: "pending", limit: 50 });
    const details = (
      await Promise.all(pending.items.map((action) => loadDetail(action.id)))
    ).filter((action): action is ActionDetail => action !== null);
    // The queue is worked oldest first, while the API lists newest first.
    details.reverse();
    queue = { details, nextCursor: pending.next_cursor };
  } catch (cause) {
    loadError = cause;
  }

  if (!queue) {
    return <ErrorPanel error={loadError} />;
  }

  const { details, nextCursor } = queue;

  return (
      <>
        <PageHeader
          eyebrow="Human in the loop"
          title="Approval queue"
          description="Decisions are bound to the tool and the exact arguments digest the approver reviewed."
        />

        {ok ? (
          <div className="banner banner--good" role="status">
            Action {ok}. The run, if any, resumes on the next worker poll.
          </div>
        ) : null}
        {error ? (
          <div className="banner banner--danger" role="alert">
            {error}
          </div>
        ) : null}

        {details.length === 0 ? (
          <section className="panel">
            <EmptyState
              title="Nothing is waiting"
              hint="Auto-approved actions skip this queue; blocked actions never enter it."
            />
          </section>
        ) : (
          <div className="queue">
            {details.map((action) => (
              <article className="panel queue__item" key={action.id}>
                <header className="queue__head">
                  <div>
                    <h2>
                      <code>{action.tool}</code>
                    </h2>
                    <div className="muted">
                      action <span className="mono">{shortId(action.id)}</span> ·{" "}
                      {formatDateTime(action.created_at)}
                    </div>
                  </div>
                  <div className="queue__policy">
                    <span className="muted">policy</span>
                    <code>{action.policy_mode ?? "require_approval"}</code>
                    {action.policy_reason ? (
                      <span className="muted">{action.policy_reason}</span>
                    ) : null}
                  </div>
                </header>

                <div className="digest">
                  <span className="muted">args_digest</span>
                  <code>{action.args_digest}</code>
                </div>

                <details className="disclosure" open>
                  <summary>Arguments under review</summary>
                  <JsonBlock value={action.args} />
                </details>

                <form action={decide} className="decision">
                  <input type="hidden" name="action_id" value={action.id} />
                  <input type="hidden" name="args_digest" value={action.args_digest} />
                  <label className="field">
                    <span>Note (optional)</span>
                    <input
                      name="note"
                      type="text"
                      maxLength={2000}
                      placeholder="Why this decision?"
                    />
                  </label>
                  <div className="decision__actions">
                    <button
                      type="submit"
                      name="decision"
                      value="approve"
                      className="button button--approve"
                    >
                      Approve exact call
                    </button>
                    <button
                      type="submit"
                      name="decision"
                      value="reject"
                      className="button button--reject"
                    >
                      Reject
                    </button>
                  </div>
                </form>
              </article>
            ))}
          </div>
        )}

        {nextCursor ? (
          <p className="muted">
            Showing the 50 newest pending actions. Decide these to reveal the rest.
          </p>
        ) : null}
      </>
    );
}
