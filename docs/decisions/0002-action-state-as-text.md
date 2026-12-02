# ADR 0002: Store action state as text with a check constraint

## Status
Accepted

## Context
The action lifecycle has a small, closed set of states (`pending`, `approved`, `running`,
`succeeded`, `failed`, `rejected`, `blocked`, `unknown`). We need database-level protection
against typos and bad writes, but the state set will grow as modules land (reconciliation,
cancellation, expiry).

Postgres native enums enforce values, but adding or removing a value requires a migration that
is awkward to run inside a transaction and poorly supported by Alembic autogenerate.

## Decision
Store state as `varchar(20)` with a named `CHECK` constraint listing the allowed values. The
Python `ActionState` enum and `ALLOWED_TRANSITIONS` map in `app/core/states.py` define the
values and legal edges. Migrations hardcode the value list so they never import application
code.

## Consequences
- Adding a state is a normal transactional migration: drop and recreate the check constraint.
- The database rejects unknown values; it does not enforce transition edges, the ledger does.
- Every read path must convert text to `ActionState` before comparing, which is centralised in
  the ledger.
- If the state set ever becomes large or hierarchical, revisit this decision.
