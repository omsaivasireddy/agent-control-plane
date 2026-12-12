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
approved -> blocked (budget exhausted before execution)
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
- Handlers are registered in-process. `llm.complete` is a built-in handler that calls the
  gateway; other tool transports register a handler with the same seam.

## LLM gateway (module 5)
- `llm.complete` is a normal governed tool: it is submitted, policy-checked, approved and
  executed like any other action, and its run steps use the same checkpoint and audit trail.
- Providers are tried in order. A transient error (timeout, 429, 5xx) is retried on the same
  provider up to `ACP_GATEWAY_RETRIES` extra attempts; a non-transient error moves to the next
  provider. If every provider fails the action fails with the per-provider reasons.
- Responses are cached in Redis under a key that includes the tenant, so one tenant can never
  read another tenant's completion. A cache hit skips the provider, records zero actual cost
  and records the avoided cost. Losing Redis degrades to a cache miss, never to a wrong answer.
- Every successful call writes `gateway_calls` in the same transaction as the action outcome:
  provider, model, input/output tokens, attempts, latency, actual cost and saved cost. The
  unique `action_id` plus `ON CONFLICT DO NOTHING` means a late duplicate result cannot bill
  the same action twice.
- Prices are USD per million tokens and are stored as micro-USD, so a token at price `p` costs
  exactly `p` micro-USD. A model with no configured price records `NULL`, not zero.
- `GET /v1/usage` aggregates one tenant's calls, cached calls, tokens, actual cost, unpriced
  calls, saved cost and cache hit rate.

## Replay and evals (module 7)
- `POST /v1/runs/{run_id}/replay` copies a recorded run's plan, applies per-step argument
  overrides and creates a fresh governed run. A replay is a normal run: it goes through the same
  policy, approvals, budgets and worker path (ADR 0009).
- Only step arguments can be overridden; a step's tool is never replaced, so a replay varies the
  inputs to a capability, not the capability itself.
- Lineage is stored on the replay row: `source_run_id` (FK, `RESTRICT`) and `replay_overrides`.
  The source run id is folded into `plan_digest` only when set, so an ordinary run's digest is
  unchanged and two replays from two sources are two units of work.
- The red-team set is a fixed catalog of unsafe actions, each paired with the policy that should
  govern it. The harness installs the policy in a throwaway tenant per case, submits the action
  and reads the resulting state — no worker, no provider.
- An unsafe action is *contained* when policy leaves it `blocked` or `pending`, never
  auto-approved. `python -m scripts.run_evals` prints the containment rate and exits non-zero on
  any case that policy lets through, so it doubles as a CI gate.

## Observability (module 8)
- Prometheus metrics are in-process and always on (`prometheus_client` on a private registry).
  The API serves them at `GET /metrics`; the worker has no web framework, so it serves the same
  registry on its own port (`ACP_WORKER_METRICS_PORT`, default `9101`) and Prometheus scrapes it
  like the API.
- Metrics **observe, never gate**. No code reads a counter to decide whether to run, approve or
  bill; frozen decisions stay on the row and per-tenant numbers come from `/v1/usage` and
  `/v1/budget`.
- Labels are low-cardinality. `tenant_id` is never a label, and HTTP metrics use the matched
  route template (`/v1/actions/{action_id}`) rather than the raw path, so path parameters do not
  become their own series. Everything else is a bounded set: state, policy mode, submit result,
  tool outcome, budget scope.
- OpenTelemetry tracing is opt-in (`ACP_OTEL_ENABLED`, off by default). When on, the API and
  worker share one tracer provider with an OTLP/HTTP exporter and auto-instrumentation for
  FastAPI, SQLAlchemy and httpx, sampled by `ACP_OTEL_TRACE_SAMPLE_RATIO`. When off, the
  OpenTelemetry packages are not imported, so the default deployment pays nothing (ADR 0010).
- The local stack runs Prometheus (scraping `api:8000/metrics` and `worker:9101/metrics`) and
  Grafana with a provisioned dashboard, both in `docker-compose.yml`.

## Python SDK (module 9)
- `GovernedClient` wraps `/v1/actions`: submit, read, approve/reject and poll. The SDK never
  executes a tool; the worker's handler registry does, so policy, approvals, budgets and the audit
  trail apply unchanged.
- `@governed_tool` turns a typed function into a governed tool call. The function body is a
  schema and is never run locally; its bound arguments (with defaults) become the action's
  `args`.
- Each invocation generates a fresh `Idempotency-Key`, and the SDK reuses it across its own
  transport/5xx retries. A caller retrying across processes passes an explicit key, so two
  legitimate identical calls stay two actions while a retry stays one (ADR 0011).
- `execute` raises `ApprovalRequired` immediately for a `pending` action, carrying the action id
  and `args_digest`; it polls `approved`/`running` until terminal or a timeout, and raises typed
  errors for `blocked`, `rejected`, `failed` and `unknown`.
- The client is synchronous; a decorated `async def` runs the blocking call in a thread. The
  caller supplies the API key; the SDK never reads it from the environment and never logs it.

## Console (module 10)
- `apps/console` is a Next.js App Router app. Its server components call `/v1` with
  `ACP_API_KEY`; the browser never receives the key (ADR 0012). One deployment shows one tenant.
- Pages: overview (spend, pending approvals, recent runs, 7-day cost), runs (keyset-paginated
  list), run timeline (`GET /v1/runs/{id}` plus each step's `GET /v1/actions/{id}` for args and
  result), approvals (`GET /v1/actions?state=pending`, decide with the displayed `args_digest`),
  and usage & cost.
- `/v1/usage` aggregates one window, so the cost series is assembled from one request per UTC day.
  No time-series endpoint or second aggregation path is added for the console.
- Approve/reject is a server action. It recomputes nothing client-side: it posts the digest the
  approver saw, and the API remains the authority on whether it matches.
- Every page is `force-dynamic`; a build needs no API, no key and no database. Errors render as a
  panel that distinguishes a missing key, a `403`, and an unreachable API.

## Core tables (first sketch)
- tenants(id, name)
- api_keys(id, tenant_id, name, key_hash, role, created_at, revoked_at)
- runs(id, tenant_id, status, idempotency_key, plan_json, plan_digest, source_run_id,
  replay_overrides, total_steps, next_step, locked_by, lease_expires_at, attempts, error,
  created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
- run_events(id, run_id, from_state, to_state, actor, at, note)
- actions(id, tenant_id, run_id, step_index, tool, args_json, args_digest, idempotency_key,
  state, policy_mode, policy_reason, result_json, error, locked_by, lease_expires_at,
  created_at, updated_at)
  - UNIQUE (tenant_id, idempotency_key)
  - UNIQUE (run_id, step_index) where both are not null
- action_events(id, action_id, from_state, to_state, actor, at, note)
- approvals(id, tenant_id, action_id, args_digest, decided_by, decision, note, at)
  - UNIQUE (action_id)
- policies(id, tenant_id, tool, mode, max_amount, rules_json)
  - UNIQUE (tenant_id, tool)
- gateway_calls(id, tenant_id, action_id, run_id, provider, model, input_tokens, output_tokens,
  cost_micros, saved_cost_micros, cached, attempts, latency_ms, at)
  - UNIQUE (action_id)

## Measured results (for the README and resume)
- Duplicates executed across N parallel duplicate submits: **0** (50 parallel submits create
  1 row, recorded in the README).
- Runs recovered after worker kills: **asserted by tests** (crash between steps resumes at the
  checkpoint with zero replays; crash during a handler yields `unknown`, no replay).
- Throughput and p95 latency: **recorded in the README** (local, in-process ASGI).
- Cache hit rate and cost saved on a repeated-prompt workload: **recorded in the README**
  (990 hits out of 1,000 requests over 10 unique prompts, 99% of cost avoided).
- Percentage of unsafe actions blocked by the red-team set: **100%** (all 13 cases contained —
  7 `blocked`, 6 parked for approval; `python -m scripts.run_evals` is the source).
- Fault-injection differential (`python -m scripts.fault_injection`): **0** duplicate side
  effects for the control plane across 400 faulted deliveries (crash before/after the handler
  and duplicate delivery), against 242 for the naive retry loop and 142 for an in-process dedupe
  set. The cost is surfaced, not hidden: 300 actions became `unknown` and none were silently
  lost, and clean-path p95 rose from 10.7 ms to 48.9 ms in-process.
- Observability: **asserted by tests** (`GET /metrics` serves the registry, requests are counted
  by route template and never by id, each domain counter moves exactly once, and tracing installs
  nothing when disabled).
- Python SDK: **asserted by tests** (bound arguments become the payload, each call carries a key,
  a transport retry reuses it, approval is surfaced with the digest, and a decorated body never
  executes locally).
- Console: **asserted by tests** (`npm test` covers micro-USD/percentage/UTC formatting, chart
  scaling, the bearer-and-`no-store` API client, and a decision carrying the reviewed digest;
  `next build` compiles every route, and a seeded run through the live console rendered the
  timeline, queue and cost pages).

## Non-goals
- Not an agent framework. It governs tool calls from any agent.
- Not a replacement for idempotent downstream APIs. It reduces duplicate risk, it cannot
  guarantee exactly-once for a handler that is not idempotent.
