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
apps/api  (FastAPI)  ------>  Postgres  (source of truth)  <------  workers/ (durable runs)
    |  routers: /v1 actions, runs, auth, admin                claim runs, execute steps
    |  services: submission -> ledger + policy + approvals
    |
    +--> tool handlers (HTTP, internal services, MCP)   [module 5: the gateway]
```

Planned later: the gateway calls real tool transports with retries and cost metering,
`apps/console` (Next.js) reads the API, and `sdk/python` wraps submission in a
`@governed_tool` decorator.

## Components

| Path | Responsibility | Status |
|---|---|---|
| `apps/api/app/core` | Settings from `ACP_*` env vars, async engine, session factory, primitives: `security` (API keys), `oidc` (JWT), `policy`, `states`, `run_states`, `roles` | module 1 + 2 + 3 + 4 |
| `apps/api/app/models` | SQLAlchemy 2.0 models; one module per aggregate | tenants, runs, run_events, actions, action_events, api_keys, policies, approvals |
| `apps/api/app/routers` | HTTP surface; validation and auth only, no business rules | `/v1` actions, runs, auth, admin |
| `apps/api/app/services` | `ledger`, `policy`, `approvals`, `submission`, `credentials`, `runs`, `execution`; all state transitions live here | module 1 + 2 + 3 + 4 |
| `apps/api/app/workers` | Run claim, leases, step execution and tool registry | module 4: durable runs |
| `apps/console` | Run timeline, approval queue, cost charts | not started |
| `sdk/python` | `@governed_tool` decorator over the submit API | not started |

## Data model

| Table | Purpose | Key constraints |
|---|---|---|
| `tenants` | Isolation boundary; every other row is scoped to one | UUID pk |
| `api_keys` | Hashed bearer credentials with a role; revocation is a timestamp, never a delete | `UNIQUE (key_hash)` |
| `runs` | Ordered plan, checkpoint and worker lease for durable execution | `UNIQUE (tenant_id, idempotency_key)` |
| `run_events` | Append-only audit of run transitions | FK to run, `RESTRICT` delete |
| `actions` | One governed tool call: args, digest, state, policy snapshot, run step | `UNIQUE (tenant_id, idempotency_key)`, `UNIQUE (run_id, step_index)` |
| `action_events` | Append-only audit of every transition | FK to action, `RESTRICT` delete |
| `policies` | Per-tool mode and spend cap; `tool='*'` is the default | `UNIQUE (tenant_id, tool)` |
| `approvals` | One decision per action, bound to the args digest | `UNIQUE (action_id)` |

Indexes exist for the read paths that matter: the approval queue
(`tenant_id, state, created_at`), a tenant's recent actions (`tenant_id, created_at`), a run
timeline (`run_id, created_at`), decisions per tenant (`tenant_id, at`), and the worker's claim
(`status, created_at`). Events are read by `(action_id, id)` and `(run_id, id)`.

Later modules add their own tables (budgets, replay records, gateway usage). Nothing is created
ahead of the module that needs it.

## Request path for a governed action

1. A bearer credential resolves a `Principal` (tenant, role, key id): an `acp_` token is
   looked up by hash, anything else is verified as an OIDC token. Tenant identity never comes
   from the body or a caller-supplied header.
2. Agent submits `tool`, `args`, `Idempotency-Key` to `POST /v1/actions`.
3. Ledger inserts the action and relies on `UNIQUE (tenant_id, idempotency_key)` to collapse
   duplicates. A duplicate submit returns the existing action, not a second execution.
4. Policy resolves the tool's mode: auto-approve, require approval, or block, and the decision
   is snapshotted on the action.
5. Auto-approved actions move to `approved`; approval-gated actions stay `pending`; blocked
   actions move to `blocked` and never execute.
6. An approver or admin decides with the digest they reviewed. A changed payload fails the
   digest check.
7. Every transition is appended to `action_events` inside the same transaction as the state
   change. Approved actions are executed by the run worker; the gateway (module 5) adds real
   tool transports, retries and metering.

## Run execution path

1. An agent submits an ordered plan to `POST /v1/runs` with an `Idempotency-Key`. The plan is
   frozen as JSONB; a duplicate key returns the existing run.
2. The worker claims a due run with `FOR UPDATE SKIP LOCKED` and takes a lease (ADR 0005).
3. For step `i`, it submits a normal governed action with key `run:{run_id}:{i}`. Policy and
   approvals therefore apply per step, and a retry returns the existing action.
4. A step that needs approval parks the run in `waiting_approval`. Approving the action moves
   the run back to `running` and clears its lease, so the worker picks it up again.
5. An approved step is committed as `running`, the handler is called with no transaction open,
   and the outcome plus the `next_step` checkpoint are recorded in one transaction.
6. If the worker dies, its lease expires and another worker resumes at `next_step`. A step whose
   action is still `running` becomes `unknown` and is not replayed, because the handler may
   already have had its side effect.
7. When every step has succeeded the run is marked `succeeded`.

## Trust boundaries

- **Agent is untrusted.** It may retry, lie, loop, or send stale arguments. Nothing it sends is
  trusted to be unique or safe.
- **API keys are hashed.** Only the SHA-256 hash is stored; the raw key is shown once and never
  logged. A revoked key fails authentication immediately. Rotation issues a new key and revokes
  the old one in the same transaction.
- **OIDC claims are trusted only after verification.** Signature, issuer, audience, expiry and
  `sub` are checked; `tenant_id` and `role` must parse to a known tenant UUID and role.
- **The worker is system code, not a caller.** Its claim queries are the only cross-tenant
  reads (ADR 0005 and ADR 0006). It never serves HTTP, and everything after a claim is scoped
  by the run's or action's `tenant_id`.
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
| Worker dies between steps | Lease expires; another worker resumes at `next_step`; completed steps are not replayed |
| Worker dies during a handler | Action and run become `unknown`; the handler is not replayed automatically |
| Worker loses its lease mid-handler | It records the action outcome but does not advance the checkpoint |
| Redis unavailable | Rate limiting degrades; correctness is unaffected |
| Approval arrives after args change | Rejected: digest mismatch |
| Key revoked mid-flight | Next request fails authentication; existing actions keep their history |
| Policy edited after submit | Action keeps its snapshot; retries are not re-evaluated |

## Non-goals

Not an agent framework, not a workflow engine, and not a replacement for idempotent downstream
APIs. See `docs/spec.md` for the full list.
