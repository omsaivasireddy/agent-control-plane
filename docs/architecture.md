# Architecture

This document is the map of the system. `docs/spec.md` is the source of truth for scope and
build order; decision records in `docs/decisions/` explain why specific choices were made.

## Shape

One governed layer between an agent and the tools it calls. The agent never talks to a tool
directly once a tool is governed: it submits an action, the control plane decides, and the
control plane executes or rejects it.

```
agent / SDK
    |
    v
apps/api  (FastAPI)
    |  routers: actions, runs, approvals, admin
    |  services: policy -> gateway -> ledger
    v
Postgres  (source of truth)          Redis  (rate limits, caches only)
    |
    v
tool handlers (HTTP, internal services, MCP)
```

Planned later: `apps/console` (Next.js) reads the API, `sdk/python` wraps submission in a
`@governed_tool` decorator, and `workers/` executes durable runs.

## Components

| Path | Responsibility | Status |
|---|---|---|
| `apps/api/app/core` | Settings from `ACP_*` env vars, async engine and session factory | scaffolded |
| `apps/api/app/models` | SQLAlchemy 2.0 models; one module per aggregate | module 1: tenants, runs, actions, action_events |
| `apps/api/app/routers` | HTTP surface; validation and auth only, no business rules | scaffolded (health only) |
| `apps/api/app/services` | `ledger`, `policy`, `gateway`; all state transitions live here | module 1: ledger |
| `apps/api/app/workers` | Durable run execution and reconciliation of `unknown` actions | scaffolded (empty) |
| `apps/console` | Run timeline, approval queue, cost charts | not started |
| `sdk/python` | `@governed_tool` decorator over the submit API | not started |

## Data model (module 1)

| Table | Purpose | Key constraints |
|---|---|---|
| `tenants` | Isolation boundary; every other row is scoped to one | UUID pk |
| `runs` | Groups actions into one agent run; durable execution is module 3 | FK to tenant |
| `actions` | One governed tool call: args, digest, state, result | `UNIQUE (tenant_id, idempotency_key)`, state check |
| `action_events` | Append-only audit of every transition | FK to action, `RESTRICT` delete |

Indexes exist for the three read paths that matter: the approval queue
(`tenant_id, state, created_at`), a tenant's recent actions (`tenant_id, created_at`), and a run
timeline (`run_id, created_at`). Events are read by `(action_id, id)`.

`api_keys`, `approvals` and `policies` are deliberately not created yet. They belong to modules
7, 2 and 2 respectively; creating them now would guess at columns that auth and policy design
have not settled.

## Request path for a governed action

1. Agent submits `tool`, `args`, `idempotency_key` (routers/actions).
2. Ledger inserts the action and relies on `UNIQUE (tenant_id, idempotency_key)` to collapse
   duplicates. A duplicate submit returns the existing action, not a second execution.
3. Policy resolves the tool's mode: auto-approve, require approval, or block.
4. Auto-approved actions move to `running` and the gateway calls the handler. Approval-gated
   actions wait for a decision bound to the arguments digest. Blocked actions never execute.
5. Every transition is appended to `action_events` inside the same transaction as the state
   change.
6. Result, error and timing are stored on the action so the run can be audited and replayed.

## Trust boundaries

- **Agent is untrusted.** It may retry, lie, loop, or send stale arguments. Nothing it sends is
  trusted to be unique or safe.
- **Postgres is authoritative.** If Redis is lost, correctness must be unaffected. Redis is for
  rate limits, caches and singleflight hints only (see ADR 0001).
- **Approval is bound to content.** An approval covers a tool name plus an arguments digest. A
  changed argument set requires a new approval.
- **Tool handlers may not be idempotent.** The control plane reduces duplicate execution; it
  cannot promise exactly-once for a handler that is not idempotent.

## Failure model

| Failure | Expected behaviour |
|---|---|
| Agent retries a submit | Same action returned; one execution at most |
| API crashes mid-transaction | Transaction rolls back; no partial state |
| Worker dies while running | Action stays `running`, then is reconciled to `unknown` and surfaced |
| Redis unavailable | Rate limiting degrades; correctness is unaffected |
| Approval arrives after args change | Rejected: digest mismatch |

## Non-goals

Not an agent framework, not a workflow engine, and not a replacement for idempotent downstream
APIs. See `docs/spec.md` for the full list.
