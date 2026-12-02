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
    |  routers: /v1 actions, auth, admin (API keys)
    |  services: submission -> ledger + policy + approvals; credentials
    v
Postgres  (source of truth)          Redis  (rate limits, caches only)
    |
    v
tool handlers (HTTP, internal services, MCP)
```

Planned later: `workers/` executes durable runs and reconciles `unknown` actions, the gateway
calls tool handlers, `apps/console` (Next.js) reads the API, and `sdk/python` wraps submission
in a `@governed_tool` decorator.

## Components

| Path | Responsibility | Status |
|---|---|---|
| `apps/api/app/core` | Settings from `ACP_*` env vars, async engine, session factory, primitives: `security` (API keys), `oidc` (JWT), `policy`, `states`, `roles` | module 1 + 2 + 3 |
| `apps/api/app/models` | SQLAlchemy 2.0 models; one module per aggregate | tenants, runs, actions, action_events, api_keys, policies, approvals |
| `apps/api/app/routers` | HTTP surface; validation and auth only, no business rules | `/v1` actions, auth, admin |
| `apps/api/app/services` | `ledger`, `policy`, `approvals`, `submission`, `credentials`; all state transitions live here | module 1 + 2 + 3 |
| `apps/api/app/workers` | Durable run execution and reconciliation of `unknown` actions | scaffolded (empty) |
| `apps/console` | Run timeline, approval queue, cost charts | not started |
| `sdk/python` | `@governed_tool` decorator over the submit API | not started |

## Data model

| Table | Purpose | Key constraints |
|---|---|---|
| `tenants` | Isolation boundary; every other row is scoped to one | UUID pk |
| `api_keys` | Hashed bearer credentials with a role; revocation is a timestamp, never a delete | `UNIQUE (key_hash)` |
| `runs` | Groups actions into one agent run; durable execution is module 4 | FK to tenant |
| `actions` | One governed tool call: args, digest, state, policy snapshot | `UNIQUE (tenant_id, idempotency_key)` |
| `action_events` | Append-only audit of every transition | FK to action, `RESTRICT` delete |
| `policies` | Per-tool mode and spend cap; `tool='*'` is the default | `UNIQUE (tenant_id, tool)` |
| `approvals` | One decision per action, bound to the args digest | `UNIQUE (action_id)` |

Indexes exist for the read paths that matter: the approval queue
(`tenant_id, state, created_at`), a tenant's recent actions (`tenant_id, created_at`), a run
timeline (`run_id, created_at`), and decisions per tenant (`tenant_id, at`). Events are read by
`(action_id, id)`.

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
   change. Execution and results arrive with the gateway (module 5).

## Trust boundaries

- **Agent is untrusted.** It may retry, lie, loop, or send stale arguments. Nothing it sends is
  trusted to be unique or safe.
- **API keys are hashed.** Only the SHA-256 hash is stored; the raw key is shown once and never
  logged. A revoked key fails authentication immediately. Rotation issues a new key and revokes
  the old one in the same transaction.
- **OIDC claims are trusted only after verification.** Signature, issuer, audience, expiry and
  `sub` are checked; `tenant_id` and `role` must parse to a known tenant UUID and role.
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
| Key revoked mid-flight | Next request fails authentication; existing actions keep their history |
| Policy edited after submit | Action keeps its snapshot; retries are not re-evaluated |

## Non-goals

Not an agent framework, not a workflow engine, and not a replacement for idempotent downstream
APIs. See `docs/spec.md` for the full list.
