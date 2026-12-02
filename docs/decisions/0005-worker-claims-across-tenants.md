# ADR 0005: The run worker claims runs across tenants

## Status
Accepted

## Context
Durable execution needs a background worker. Unlike every HTTP caller, a worker has no
principal: it does not act for one tenant, it executes whatever is due. Claiming the next run
therefore cannot filter by `tenant_id`, because the worker does not know it in advance.
Enumerating tenants to claim per tenant would be a second unscoped read and a worse one: it
loads every tenant on every poll.

`AGENTS.md` invariant 7 says every query filters `tenant_id`; the only exception so far is
admin endpoints. That rule is right for request handling and needs a deliberate exception for
system work.

## Decision
`claim_next_run` in `app/services/runs.py` is the only cross-tenant query in the system:

- It is called only by `app/workers/runner.py`, never by a router.
- It returns at most one run, locked with `SELECT ... FOR UPDATE SKIP LOCKED`.
- The run's `tenant_id` is then passed to every subsequent query: step submission, execution,
  checkpoint, audit. Nothing downstream is unscoped.
- The worker never returns a row to a caller and never serves HTTP.

The worker owns a run through a lease (`locked_by`, `lease_expires_at`). A crashed worker stops
renewing the lease; another worker claims the run once it expires. A run whose in-flight step
is still `running` is moved to `unknown` rather than re-executed, because the handler may
already have run.

## Consequences
- Durable execution gets a claim path without weakening tenant scoping anywhere else.
- A per-tenant worker deployment would need a different claim query; this ADR would be
  revisited, not bypassed.
- The worker's database credential can read every tenant. A stricter deployment would run the
  worker under a dedicated role or row-level security; the code assumes that boundary is
  handled by the deployment.
- Every additional cross-tenant query needs its own ADR.
