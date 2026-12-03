# ADR 0006: The worker executes approved standalone actions

## Status
Accepted

## Context
Module 5 adds the LLM gateway, which is invoked through the normal governed action path. That
path includes actions submitted directly to `POST /v1/actions`, not only steps inside a run.
Those actions can be auto-approved, or approved by an approver, but until now only run steps
had an executor.

The run worker has no tenant principal: it executes whatever is due. Executing standalone
actions therefore needs the same deliberate exception to tenant scoping that
`claim_next_run` already has (ADR 0005). It also needs ownership: a worker can die after the
handler has already had its side effect, and the next worker must not call the handler again.

## Decision
`app/services/execution.py` owns two additional cross-tenant queries:

- `claim_next_action` selects one `approved` action with `run_id IS NULL`, locks it with
  `SELECT ... FOR UPDATE SKIP LOCKED`, takes a lease (`locked_by`, `lease_expires_at`) and
  moves it to `running` through `transition_action`.
- `reconcile_stale_actions` finds standalone actions that are still `running` with an expired
  lease and moves them to `unknown`. It never re-executes them.

Both queries are called only by `app/workers/runner.py`, never by a router. After the claim,
every query is scoped by the action's `tenant_id`. Run-step actions are excluded by
`run_id IS NULL`; they are owned by the run lease and executed by `advance_run`, so the two
paths cannot claim the same row.

A worker renews its action lease before invoking the handler and before recording the
outcome. A late result from a worker that lost its lease may still settle an action from
`unknown` to `succeeded` or `failed`; the outcome is real even though the lease is gone.

## Consequences
- The gateway can execute both `POST /v1/actions` and run steps without a second execution
  path in the API.
- The worker gains two more cross-tenant queries. They are worker-only and explicitly
  documented, but the worker's database credential can still read every tenant; a stricter
  deployment should run it under a dedicated role or row-level security.
- A per-tenant worker deployment would need a different claim query; this ADR would be
  revisited, not bypassed.
- Every additional cross-tenant query needs its own ADR.
