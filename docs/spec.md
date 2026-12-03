# Agent Control Plane: Spec

## Pitch
Agents are risky in production because they retry, loop, overspend and act without oversight.
Agent Control Plane is a self-hosted, multi-tenant service that makes agent tool calls
idempotent, policy-checked, approvable and replayable.

## Rules for every change (read this before writing code)
1. Every state change happens inside one database transaction.
2. Idempotency is enforced by a unique constraint in Postgres, never by app-level checks alone.
3. Every state transition writes a row to the audit table.
4. Approval is bound to the exact tool name and arguments (store and compare a digest).
5. Every module ships with tests. Concurrency and crash behaviour get their own tests.
6. No secrets in code. Config comes from `ACP_*` environment variables.
7. Keep functions small and typed. Run `make lint` and `make test` before each commit.

## Modules and build order
1. Action ledger: idempotent submit, state machine, audit log
2. Policy engine: per-tool rules (auto-approve, require approval, block), spend caps,
   approval bound to the argument digest
3. Auth and API surface: API keys, OIDC/JWT, roles (agent, approver, admin, viewer),
   versioned `/v1` endpoints
4. Durable runs: multi-step runs checkpointed in Postgres, resume after worker crash
5. LLM gateway: provider routing, fallback, retries, cache, token and cost metering
6. Budgets and limits: per-tenant and per-run budgets, Redis rate limits
7. Replay and evals: record runs, replay against a new prompt or model, red-team set for policies
8. Observability: OpenTelemetry traces, Prometheus metrics, dashboard
9. Python SDK: `@governed_tool` decorator
10. Console UI: run timeline, approval queue, cost charts

Auth moved ahead of its original slot (ADR 0004): tenant identity is needed by every endpoint,
so the API cannot exist without it.

## Auth (module 3)
- API keys are random 256-bit tokens prefixed `acp_`; only the SHA-256 hash is stored. The raw
  key is printed once by the CLI. A revoked key fails authentication immediately.
- OIDC/JWT is optional. When `ACP_OIDC_ISSUER`, `ACP_OIDC_AUDIENCE` and `ACP_OIDC_JWKS_URL` are
  set, tokens are verified against the JWKS for signature, issuer, audience, expiry and `sub`.
  `tenant_id` and `role` come from configurable claims and are validated.
- Admins create, list, revoke and rotate keys for their own tenant. Rotation issues a new key
  and revokes the old one; stored rows are never deleted, so audit history keeps a target.
- Roles: `agent` submits, `approver` decides, `admin` does both plus key management, `viewer`
  reads.

## Policy semantics
- Exact tool match beats the tenant default (`tool='*'`).
- No matching policy means require approval.
- `max_amount` reads `args[amount]`, or the field named by `rules_json.amount_field`. Above the
  cap escalates to approval; a missing or invalid amount with a cap also requires approval.
- The decision is snapshotted on the action (`policy_mode`, `policy_reason`). A retry never
  re-evaluates policy, so an edited policy cannot silently change an existing action.

## Action state machine
pending -> approved -> running -> succeeded | failed
pending -> rejected
pending -> blocked (policy)
running -> unknown (worker died; a late result or reconciliation can settle it)
unknown -> succeeded | failed (late result or explicit reconciliation)

## Run state machine
pending -> running -> succeeded
pending -> running -> waiting_approval -> running
pending -> running -> failed | blocked | unknown
pending -> canceled
waiting_approval -> failed (step rejected) | canceled

## Durable execution
- A run is an ordered plan stored as JSONB on the row. Each step becomes a normal action, so
  policy, approvals and the audit trail apply unchanged.
- The step's idempotency key is deterministic (`run:{run_id}:{index}`). Re-submitting after a
  crash returns the existing action instead of creating a second one.
- `next_step` advances in the same transaction that records the step's outcome. A crash can
  neither replay a completed step nor skip an unstarted one.
- Workers own a run through a lease (`locked_by`, `lease_expires_at`). A dead worker stops
  renewing; another worker claims the run when the lease expires.
- A step left `running` means the handler may already have run. The action and run become
  `unknown`; they are never replayed automatically.
- Handlers are registered in-process. The gateway (module 5) adds real tool transports, retries
  and cost metering on top of this seam.

## Core tables (first sketch)
- tenants(id, name)
- api_keys(id, tenant_id, name, key_hash, role, created_at, revoked_at)
- runs(id, tenant_id, status, idempotency_key, plan_json, plan_digest, total_steps,
  next_step, locked_by, lease_expires_at, attempts, error, created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
- run_events(id, run_id, from_state, to_state, actor, at, note)
- actions(id, tenant_id, run_id, step_index, tool, args_json, args_digest, idempotency_key,
  state, policy_mode, policy_reason, result_json, error, created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
  - UNIQUE (run_id, step_index) where both are not null
- action_events(id, action_id, from_state, to_state, actor, at, note)
- approvals(id, tenant_id, action_id, args_digest, decided_by, decision, note, at)
  - UNIQUE (action_id)
- policies(id, tenant_id, tool, mode, max_amount, rules_json)
  - UNIQUE (tenant_id, tool)

## Measured results (for the README and resume)
- Duplicates executed across N parallel duplicate submits: **0** (50 parallel submits create
  1 row, recorded in the README).
- Runs recovered after worker kills: **asserted by tests** (crash between steps resumes at the
  checkpoint with zero replays; crash during a handler yields `unknown`, no replay).
- Throughput and p95 latency: **recorded in the README** (local, in-process ASGI).
- Cache hit rate and cost saved on a repeated-prompt workload: pending module 5.
- Percentage of unsafe actions blocked by the red-team set: pending module 7.

## Non-goals
- Not an agent framework. It governs tool calls from any agent.
- Not a replacement for idempotent downstream APIs. It reduces duplicate risk, it cannot
  guarantee exactly-once for a handler that is not idempotent.
