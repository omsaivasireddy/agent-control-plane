# Agent Control Plane: Spec

## Pitch
Agents are risky in production because they retry, loop, overspend and act without oversight.
Agent Control Plane is a self-hosted, multi-tenant service that makes agent tool calls
exactly-once, budgeted, approvable and replayable.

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
running -> unknown (worker died; needs reconciliation)

## Core tables (first sketch)
- tenants(id, name)
- api_keys(id, tenant_id, name, key_hash, role, created_at, revoked_at)
- runs(id, tenant_id, status, created_at, updated_at)
- actions(id, tenant_id, run_id, tool, args_json, args_digest, idempotency_key,
  state, policy_mode, policy_reason, result_json, error, created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
- action_events(id, action_id, from_state, to_state, actor, at, note)
- approvals(id, tenant_id, action_id, args_digest, decided_by, decision, note, at)
  - UNIQUE (action_id)
- policies(id, tenant_id, tool, mode, max_amount, rules_json)
  - UNIQUE (tenant_id, tool)

## Measured results to record (for the README and resume)
- Duplicates executed across N parallel duplicate submits (target 0)
- Runs recovered after worker kills
- Throughput and p95 latency (Locust)
- Cache hit rate and cost saved on a repeated-prompt workload
- Percentage of unsafe actions blocked by the red-team set

## Non-goals
- Not an agent framework. It governs tool calls from any agent.
- Not a replacement for idempotent downstream APIs. It reduces duplicate risk, it cannot
  guarantee exactly-once for a handler that is not idempotent.
