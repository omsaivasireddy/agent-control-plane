# ADR 0008: Budgets gate execution with row-locked counters

## Status
Accepted

## Context
A tenant can spend an unbounded amount of money through tools that call a paid provider, and a
single run can loop over many steps. We need per-tenant and per-run ceilings on both spend and
the number of executed actions. The ledger is the source of truth and every state change must
stay auditable and crash-safe: a limit that is checked in one transaction and enforced in
another can be raced, and a limit kept only in Redis disappears when Redis is lost.

The hard part is that cost is only known *after* a provider call returns, while the budget must
be decided *before* the call starts.

## Decision
Budgets live in Postgres in a `budgets` table: one `tenant` row per tenant and an optional
`run` row per run, enforced by partial unique indexes (`scope = 'tenant'` on `tenant_id`,
`scope = 'run'` on `run_id`). Limits are nullable; a missing row or a null limit means
unlimited. Counters are `spent_micros` (micro-USD) and `spent_actions`.

Enforcement happens at execution time in the worker, not at submission:

- `reserve_budget_action` locks the tenant row and, when present, the run row with
  `SELECT ... FOR UPDATE`, raises `BudgetExceeded` if either limit is already reached, and
  otherwise increments `spent_actions` by one. The caller runs this **in the same transaction
  as the action's `approved -> running` transition**, so a crash before the handler cannot burn
  budget and a rejection cannot start a call.
- Locks are always taken tenant-then-run so two workers cannot deadlock.
- On rejection the worker transitions the action to a new terminal-ish state `blocked`
  (`approved -> blocked`) and writes the usual audit row; a run whose step is blocked finishes
  as `blocked`.

Cost is recorded in the outcome transaction, not at reservation time. `record_budget_cost`
adds actual `cost_micros` to the tenant and run counters, and it is called **only when the
matching `gateway_calls` row was newly inserted**. Because that insert is unique per call, a
late duplicate result cannot bill the budget twice. A provider that reports no cost (unpriced
model) records nothing rather than zero.

Cost can overshoot the limit by at most the one call that was already in flight when the limit
was crossed; the next action is blocked. This is accepted: the alternative is holding a
database transaction open across a network call, which the concurrency rules forbid.

Submission rate limiting is a separate, best-effort concern. It is off by default, lives in
Redis behind `ACP_RATE_LIMIT_ENABLED`, and **fails open** on any Redis error. It exists to
shed load, never to enforce correctness, so it does not appear in the budget table.

## Consequences
- Budget enforcement is exact for the action count and monotonic for cost; a tenant cannot
  start an action that the committed counters say is unaffordable.
- Budgets are durable across restarts and are evaluated under a row lock, so concurrent
  workers cannot oversell the same budget.
- A rejected action is visible in the ledger as `blocked` with a reason; nothing is silently
  dropped, and replay still works because `blocked` is terminal.
- The run's idempotency digest includes the requested limits when they are set, so the same key
  with a different budget is a conflict rather than a silent reuse.
- Setting a limit never resets `spent_*`; raising a limit is how an operator unblocks a tenant.
- Rate limiting degrades to "allow" when Redis is down by design; it is a protection, not a
  guarantee, and no correctness path reads it.
