# ADR 0003: Insert-first idempotency with a caller-owned transaction

## Status
Accepted

## Context
Duplicate submits arrive concurrently from retrying agents, clients and workers. A
select-then-insert check is racy: both requests see no row and both insert. Catching a unique
violation after the fact also leaves the session in a failed transaction and makes it easy to
execute the tool twice while recovering.

## Decision
Submission is a single `INSERT ... ON CONFLICT (tenant_id, idempotency_key) DO NOTHING
RETURNING id`. If a row is returned, the caller won. If not, the caller lost the race (or
reused the key) and reads the existing row. A loser that finds a different tool or argument
digest gets `IdempotencyConflict` instead of a silent replay.

Ledger functions never commit. The caller owns the unit of work, so the insert, the audit row
and any follow-up transition commit together. This keeps the service composable for routers,
workers and tests.

## Consequences
- Concurrency is decided by the unique index, not by application timing.
- Duplicate submits return the original action with `created=False`; no second execution.
- Reusing a key for a different payload is a client error, not a cache hit.
- Callers must commit; a forgotten commit rolls the action back, which is safe.
- The unique index is a hot write path. Keys are tenant-scoped, so contention is per tenant.
