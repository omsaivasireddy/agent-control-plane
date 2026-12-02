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
2. Policy engine: per-tool rules (auto-approve, require approval, block), spend caps
3. Durable runs: multi-step runs checkpointed in Postgres, resume after worker crash
4. LLM gateway: provider routing, fallback, retries, cache, token and cost metering
5. Budgets and limits: per-tenant and per-run budgets, Redis rate limits
6. Replay and evals: record runs, replay against a new prompt or model, red-team set for policies
7. Auth: API keys, OIDC/JWT, roles (admin, approver, viewer)
8. Observability: OpenTelemetry traces, Prometheus metrics, dashboard
9. Python SDK: `@governed_tool` decorator
10. Console UI: run timeline, approval queue, cost charts

## Action state machine
pending -> approved -> running -> succeeded | failed
pending -> rejected
pending -> blocked (policy)
running -> unknown (worker died; needs reconciliation)

## Core tables (first sketch)
- tenants(id, name)
- api_keys(id, tenant_id, key_hash, role)
- runs(id, tenant_id, status, created_at)
- actions(id, tenant_id, run_id, tool, args_json, args_digest, idempotency_key,
  state, result_json, error, created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
- action_events(id, action_id, from_state, to_state, actor, at, note)
- approvals(id, action_id, args_digest, decided_by, decision, at)
- policies(id, tenant_id, tool, mode, max_amount, rules_json)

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
