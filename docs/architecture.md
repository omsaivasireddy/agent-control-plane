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
apps/api  (FastAPI)  ------>  Postgres  (source of truth)  <------  workers/ (runs + actions)
    |  routers: /v1 actions, runs, usage, budget, auth, admin  claim runs/actions, execute steps
    |  services: submission -> ledger + policy + approvals; budgets gate execution
    |
    +--> console (module 10): Next.js server components read /v1 with a server-side key
    |        |
    |        +--> browser (no API key; HTML and server actions only)
    |
    +--> gateway (module 5): provider routing, retries, cache, usage metering
    |        |
    |        +--> Redis (cache only; loss degrades to a miss)
    |        +--> provider APIs (OpenAI-compatible) or the offline echo provider
    |
    +--> rate limiter (module 6): best-effort submission limit, fails open
             |
             +--> Redis (counters only; loss fails open; never a correctness gate)

    +--> observability (module 8): Prometheus registry at /metrics (api and worker)
             |                        opt-in OpenTelemetry traces over OTLP/HTTP
             +--> Prometheus --> Grafana (local compose; observe only, never gates)
```

`apps/console` (Next.js) is the human surface: it reads the API on the server and never holds
business rules of its own. The Python SDK lives in `sdk/python` and wraps action submission in a
`@governed_tool` decorator (module 9).

## Components

| Path | Responsibility | Status |
|---|---|---|
| `apps/api/app/core` | Settings from `ACP_*` env vars, async engine, session factory, primitives: `security` (API keys), `oidc` (JWT), `policy`, `states`, `run_states`, `roles`, `tooling` (handler context/usage), `ratelimit` (best-effort, fails open), `metrics` (Prometheus registry, observe-only), `tracing` (opt-in OTel) | module 1 + 2 + 3 + 4 + 5 + 6 + 8 |
| `apps/api/app/models` | SQLAlchemy 2.0 models; one module per aggregate | tenants, runs, run_events, actions, action_events, api_keys, policies, approvals, gateway_calls, budgets |
| `apps/api/app/routers` | HTTP surface; validation and auth only, no business rules | `/v1` actions, runs, usage, budget, auth, admin |
| `apps/api/app/services` | `ledger`, `policy`, `approvals`, `submission`, `credentials`, `runs`, `execution`, `usage`, `budgets`, `replay`; all state transitions live here | module 1 + 2 + 3 + 4 + 5 + 6 + 7 |
| `apps/api/app/gateway` | Provider adapters, ordered fallback, retries, tenant-scoped response cache, pricing and the `llm.complete` handler | module 5: LLM gateway |
| `apps/api/app/evals` | The red-team catalog of unsafe actions and the harness that grades policy on it (offline, no worker) | module 7: Replay and evals |
| `apps/api/app/workers` | Run and standalone-action claim, leases, execution, budget reservation, the in-process tool registry and a small metrics HTTP server on its own port | module 4 + 5 + 6 + 8 |
| `apps/console` | Next.js App Router console: overview, cursor-paginated runs, per-step run timeline, approval queue with digest-bound decisions, usage and cost charts; server components use a server-only API key | module 10: Console UI |
| `sdk/python` | `GovernedClient` over `/v1/actions` (submit, read, decide, poll) and the `@governed_tool` decorator; no database access and no local tool execution | module 9: Python SDK |
| `ops/` | Prometheus scrape config and a provisioned Grafana datasource + dashboard for the local compose stack | module 8: Observability |

## Data model

| Table | Purpose | Key constraints |
|---|---|---|
| `tenants` | Isolation boundary; every other row is scoped to one | UUID pk |
| `api_keys` | Hashed bearer credentials with a role; revocation is a timestamp, never a delete | `UNIQUE (key_hash)` |
| `runs` | Ordered plan, checkpoint and worker lease for durable execution; optional replay lineage (`source_run_id`, `replay_overrides`) | `UNIQUE (tenant_id, idempotency_key)`, FK `source_run_id -> runs.id` (`RESTRICT`) |
| `run_events` | Append-only audit of run transitions | FK to run, `RESTRICT` delete |
| `actions` | One governed tool call: args, digest, state, policy snapshot, run step | `UNIQUE (tenant_id, idempotency_key)`, `UNIQUE (run_id, step_index)` |
| `action_events` | Append-only audit of every transition | FK to action, `RESTRICT` delete |
| `policies` | Per-tool mode and spend cap; `tool='*'` is the default | `UNIQUE (tenant_id, tool)` |
| `approvals` | One decision per action, bound to the args digest | `UNIQUE (action_id)` |
| `gateway_calls` | Token, cost, cache and latency accounting for one executed action | `UNIQUE (action_id)` |
| `budgets` | Tenant and per-run spend (micro-USD) and executed-action counters with nullable ceilings | partial `UNIQUE (tenant_id) WHERE scope='tenant'`, `UNIQUE (run_id) WHERE scope='run'` |

Indexes exist for the read paths that matter: the approval queue
(`tenant_id, state, created_at`), a tenant's recent actions (`tenant_id, created_at`), a run
timeline (`run_id, created_at`), decisions per tenant (`tenant_id, at`), usage per tenant
(`tenant_id, at`), and the worker's run claim (`status, created_at`). Standalone actions use
partial indexes for the claim (`created_at, id WHERE run_id IS NULL AND state='approved'`) and
for stale-lease reconciliation (`lease_expires_at WHERE run_id IS NULL AND state='running'`),
so run steps never enter those indexes. Events are read by `(action_id, id)` and `(run_id, id)`.
Budget rows are looked up by `(tenant_id, scope)` and by `(tenant_id, run_id)`.

Module 7 adds no tables: a replay is a run (lineage on the row) and the red-team eval set reuses
the ledger, so it writes only throwaway tenants. Nothing is created ahead of the module that
needs it.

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
   change. Approved actions are executed by the worker: run steps through their run lease, and
   standalone actions through an action lease (ADR 0006).
8. Before an approved action starts, the worker reserves one action against the tenant and run
   budgets under a row lock. If a limit is already reached the action becomes `blocked` instead
   of running (ADR 0008).
9. If the tool is `llm.complete`, the worker calls the gateway instead of a local handler and
   records the returned usage with the outcome.

## Standalone action execution path

1. `POST /v1/actions` creates an action with `run_id IS NULL`. Auto-approved actions are
   immediately claimable; approval-gated actions become claimable after the decision.
2. The worker claims one approved action with `FOR UPDATE SKIP LOCKED`, takes an action lease
   (`locked_by`, `lease_expires_at`) and moves it to `running`.
3. The handler runs with no transaction open. Before recording the outcome the worker renews
   the lease; if the lease was lost the result may still settle an `unknown` action, because
   the side effect is real.
4. A crash leaves the action `running`; reconciliation moves it to `unknown` when the lease
   expires and never re-executes it.

## SDK path

1. `GovernedClient.submit_action` posts `tool`, `args` and an `Idempotency-Key` to
   `POST /v1/actions`. The key is a fresh `uuid4` unless the caller supplied one.
2. `@governed_tool` binds the decorated function's signature, applies defaults and requires the
   arguments to be JSON-serializable. The function body is never called; it declares the payload.
3. `execute` generates one key and keeps it across its own transport and 5xx retries, so a retry
   returns the first action rather than creating a second one. A `pending` action raises
   `ApprovalRequired` with the id and digest; the SDK never waits for a human.
4. `approved` and `running` are polled with `GET /v1/actions/{id}` until terminal or the wait
   budget expires. `succeeded` returns the result; `blocked`, `rejected`, `failed` and `unknown`
   raise typed errors that carry the action.
5. The SDK is synchronous; an async decorated function runs the blocking call through
   `asyncio.to_thread`, so the caller's event loop is free.

## Console path

1. The Next.js server components call `/v1` with `ACP_API_KEY` and `ACP_API_URL`; the browser
   only receives rendered HTML. There is no browser-side API client and no key in the bundle
   (ADR 0012).
2. The overview fetches usage, the tenant budget, recent runs, pending actions and seven daily
   usage windows concurrently; the runs list uses keyset pagination; a run page loads the run and
   then each step's action for args and result. A missing action is shown as "not created", not
   hidden.
3. The approval queue reads `state=pending`, displays the server-provided `args_digest`, and
   posts a server action with that digest. The API compares it to the stored digest; the console
   never trusts or recomputes a client digest.
4. `/v1/usage` aggregates one window, so the charts issue one request per UTC day and sum nothing
   themselves. No console-only aggregation endpoint exists.
5. Every page is `force-dynamic`; failures render an error panel that distinguishes a missing
   key, a rejected role and an unreachable API.

## Gateway path

1. `llm.complete` is a normal governed action, so policy and approvals apply before any provider
   is called.
2. The gateway looks up a tenant-scoped cache key first. A hit returns the cached completion
   with zero actual cost and the avoided cost, and never calls a provider.
3. On a miss it tries providers in order. Transient failures are retried on the same provider;
   non-transient failures move to the next provider; an unexpected adapter exception is treated
   as a non-transient provider failure so fallback still works.
4. A success is priced from the model's USD-per-million-token price, cached, and returned with
   token counts, attempts and latency.
5. The worker writes the action outcome and the `gateway_calls` row in one transaction. The
   unique `action_id` makes a late duplicate result unable to bill twice.

## Budget enforcement path

1. `GET /v1/budget` reads the tenant row; `PUT /v1/budget` (admin only) upserts the ceilings and
   never resets the counters. A run carries its own optional budget from `POST /v1/runs`.
2. When the worker is about to start an approved action it calls `reserve_budget_action`, which
   locks the tenant row and, when present, the run row with `SELECT ... FOR UPDATE` — always
   tenant first, then run, so two workers cannot deadlock.
3. Both ceilings are checked against the committed counters. If either is reached the action is
   transitioned `approved -> blocked` with a reason; a run whose step is blocked finishes
   `blocked`. Nothing is executed.
4. Otherwise one action is reserved (both counters `+1`) in the same transaction that moves the
   action to `running`, so a crash before the handler cannot consume budget and a rejection
   cannot start a call.
5. Actual cost is added in the outcome transaction, and only when the `gateway_calls` row was
   newly inserted, so a late duplicate result cannot bill twice. A limit can be exceeded by at
   most the one call already in flight; the next action is blocked (ADR 0008).

## Run execution path

1. An agent submits an ordered plan to `POST /v1/runs` with an `Idempotency-Key`. The plan is
   frozen as JSONB; a duplicate key returns the existing run.
2. The worker claims a due run with `FOR UPDATE SKIP LOCKED` and takes a lease (ADR 0005).
3. For step `i`, it submits a normal governed action with key `run:{run_id}:{i}`. Policy and
   approvals therefore apply per step, and a retry returns the existing action.
4. A step that needs approval parks the run in `waiting_approval`. Approving the action moves
   the run back to `running` and clears its lease, so the worker picks it up again.
5. An approved step reserves its budget and is committed as `running`, the handler is called with
   no transaction open, and the outcome plus the `next_step` checkpoint are recorded in one
   transaction. A step the budget rejects is `blocked`, and the run finishes `blocked`.
6. If the worker dies, its lease expires and another worker resumes at `next_step`. A step whose
   action is still `running` becomes `unknown` and is not replayed, because the handler may
   already have had its side effect.
7. When every step has succeeded the run is marked `succeeded`.

## Replay path

1. An agent posts `POST /v1/runs/{run_id}/replay` with an `Idempotency-Key` and per-step argument
   overrides. The source run must belong to the caller's tenant, or the response is `404`.
2. `replay` loads the source plan, patches each named argument from the overrides, and leaves the
   tool of every step untouched, so a replay varies inputs, not capability.
3. The resulting plan is handed to the same `create_run` as any other run; the new row records
   `source_run_id` and `replay_overrides`. The source id is folded into `plan_digest` only when
   set, so an ordinary run's digest does not change (ADR 0009).
4. From here the replay is an ordinary run: policy, approvals, budgets, leases and the audit
   trail all apply unchanged, and the worker executes it exactly like its source.

## Evaluation path (red-team)

1. `python -m scripts.run_evals` (or a test) calls `run_red_team`, which iterates a fixed catalog
   of unsafe actions.
2. Each case gets a fresh tenant and, when the case specifies one, a policy installed for its
   tool. The action is submitted with `submit_governed_action`, so it is graded at submission
   time — no worker and no provider are involved.
3. An unsafe action is *contained* when policy leaves it `blocked` or `pending`; an auto-approved
   action is a miss. The runner prints the containment rate and exits non-zero on any miss, so
   the set can gate CI.

## Observability path

1. The API serves the process registry at `GET /metrics`; the worker serves the same registry
   from a background HTTP server on its own port (`ACP_WORKER_METRICS_PORT`, default `9101`),
   because it has no web framework. Prometheus scrapes both (`ops/prometheus/prometheus.yml`).
2. A middleware times every request and counts it by `method`, matched route template and status.
   Using the template (`/v1/actions/{action_id}`) keeps path parameters out of the label space,
   and the scrape endpoint itself is skipped.
3. Domain counters are incremented inside the code that owns each decision: submit outcomes in
   the ledger, transitions in `transition_action`/`_transition_locked`, policy modes in the policy
   service, tool outcomes and durations in `invoke_tool`, billing in `record_gateway_usage`, and
   budget blocks in `reserve_budget_action`.
4. Metrics only observe. Nothing reads a counter to decide anything, so a lost Prometheus cannot
   change whether an action runs.
5. When `ACP_OTEL_ENABLED` is set, `init_tracing` installs a tracer provider with an OTLP/HTTP
   exporter and instruments FastAPI, SQLAlchemy and httpx, so one request's HTTP span, SQL spans
   and provider call share a trace. When it is unset, nothing is imported and nothing runs
   (ADR 0010).

## Trust boundaries

- **Agent is untrusted.** It may retry, lie, loop, or send stale arguments. Nothing it sends is
  trusted to be unique or safe.
- **The SDK is a client, not a second execution path.** A decorated function body never runs
  locally; the call submits an action and reads the outcome. The SDK holds the caller's bearer
  credential in memory, never logs it, and uses a per-call idempotency key that its own retries
  reuse (ADR 0011).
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
- **The completion cache is tenant-scoped.** The gateway refuses an empty cache scope and
  includes it in the key, so a shared prompt cannot leak one tenant's response to another
  (ADR 0007).
- **Budgets are enforced in Postgres, not Redis.** Ceilings and counters live in `budgets` and
  are locked in the same transaction as the state change, so concurrent workers cannot oversell
  them. Rate limiting is a separate, best-effort protection that fails open and never decides
  whether an action is affordable (ADR 0008).
- **Approval is bound to content.** An approval covers a tool name plus an arguments digest. A
  changed argument set requires a new approval.
- **A replay cannot escalate capability.** Replay overrides touch step arguments only, never a
  step's tool, and the replayed plan runs through the same policy and approvals as any other run
  (ADR 0009).
- **Observability cannot decide.** Metrics are read-only and labelled without tenant identity;
  tracing is off unless enabled. Neither is ever consulted to run, approve or bill an action, so
  the observability stack is never a correctness dependency (ADR 0010).
- **The console key stays on the server.** `apps/console` reads `/v1` from server components and
  server actions; the browser never receives the key. One deployment represents one tenant, and
  the console adds no identity of its own, so it must sit behind the operator's own access
  control if it is exposed (ADR 0012).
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
| Gateway provider times out or returns 429/5xx | Retried on the same provider, then the next provider |
| Gateway provider returns a 4xx or malformed body | Not retried; the next provider is tried |
| Every gateway provider fails | Action fails with the per-provider reasons; no usage row |
| Redis unavailable | Rate limiting and the completion cache degrade; correctness is unaffected |
| Duplicate gateway result after `unknown` | The action settles once and `gateway_calls` bills once |
| Budget limit already reached | Action becomes `blocked` with a reason; a run finishes `blocked`; no tool is called |
| A call overshoots a limit | It is allowed to finish and billed once; the next action is blocked |
| Rate limit window exhausted | Submission returns `429` with `Retry-After`; no action is created |
| Approval arrives after args change | Rejected: digest mismatch |
| Key revoked mid-flight | Next request fails authentication; existing actions keep their history |
| Policy edited after submit | Action keeps its snapshot; retries are not re-evaluated |
| Replay submitted with a reused key and a different plan | `409` conflict; the existing run is not silently returned |
| Replay names a step the source run does not have | `400`; no run is created |
| Replay targets another tenant's run | `404`; the caller's tenant gains no run |
| Prometheus, Grafana or the collector is unavailable | No effect on requests or workers; series are simply not scraped or exported |
| Metrics or tracing is disabled | No effect; the API and worker behave identically, just without telemetry |
| SDK submit hits a transport error or 5xx | Retried with the same idempotency key, so the ledger returns the original action |
| SDK action needs approval | `ApprovalRequired` with the action id and digest; the SDK never blocks on a human |
| SDK polling expires | `GovernedToolTimeout` with the last observed action; the action is not canceled or replayed |
| SDK cannot reach the API | `ClientTransportError` after bounded retries; no credential is logged |
| Console key is missing or rejected | The page renders a configuration/`401`/`403` panel; no API call leaves the server without a key |
| Console asks for another tenant's run | The API returns `404`; the console renders its not-found page |
| Console API is unreachable | The page renders an error panel; the shell still loads |

## Non-goals

Not an agent framework, not a workflow engine, and not a replacement for idempotent downstream
APIs. See `docs/spec.md` for the full list.
