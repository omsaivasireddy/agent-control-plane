# Agent Control Plane

A self-hosted, multi-tenant control plane for LLM agents. It sits between an agent and its tools
and makes tool calls idempotent, policy-checked, approvable and replayable.

> Status: module 10 of 10. The idempotent ledger, policy engine, approvals, `/v1` API with
> API-key and OIDC auth, durable runs that resume after a worker crash, the LLM gateway
> (provider fallback, retries, tenant-scoped cache, token/cost metering), per-tenant and
> per-run budgets, run replay with a red-team policy eval set, observability (Prometheus
> metrics served by the API and worker, plus opt-in OpenTelemetry traces), the Python SDK
> (`GovernedClient` + `@governed_tool`) and the Next.js console (run timeline, approval
> queue, cost charts) work end to end.

## What works today
- `POST /v1/actions` with an `Idempotency-Key`: concurrent duplicates create exactly one action.
- Policy per tool: auto-approve, require approval, block, plus a spend cap that escalates to
  approval. No policy means require approval.
- Approvals bound to the exact arguments: a changed payload fails the digest check.
- Append-only audit of every transition, tenant-scoped reads, cursor-paginated action list.
- Two ways in: hashed API keys (`Authorization: Bearer acp_...`) and OIDC/JWT bearer tokens.
- Admins manage their tenant's keys over HTTP: create, list, revoke, rotate.
- Durable runs: `POST /v1/runs` with ordered steps, executed by a leased worker, checkpointed
  after every step. A crashed worker's run is resumed by another worker; an in-flight step is
  reported as `unknown`, never replayed.
- Standalone actions are executed by the same worker through an action lease, with stale leases
  reconciled to `unknown` instead of replayed.
- LLM gateway: `llm.complete` is a governed action. Providers are tried in order with retries,
  responses are cached per tenant, and every call records tokens, cost and latency.
  `GET /v1/usage` aggregates them.
- Budgets: per-tenant and per-run limits on spend (micro-USD) and executed action count, checked
  under a row lock before a tool runs. An action that would exceed a limit is blocked, not
  executed. `GET`/`PUT /v1/budget` configure the tenant ceiling.
- Optional submission rate limiting over Redis (`ACP_RATE_LIMIT_ENABLED`), off by default and
  failing open when Redis is unavailable.
- Replay: `POST /v1/runs/{id}/replay` re-runs a recorded run with per-step argument overrides as
  a fresh governed run, keeping its lineage (`source_run_id`). Only arguments change, never a
  step's tool, so a replay cannot smuggle in a new capability.
- A red-team eval set of unsafe actions graded against policy
  (`python -m scripts.run_evals`): every case is contained, and the command exits non-zero if any
  is auto-approved, so it works as a CI gate.
- Observability: Prometheus metrics for requests, ledger outcomes, policy decisions, tool runs,
  gateway spend and budget blocks, served at `/metrics` by the API and, on its own port, by the
  worker. Labels stay low-cardinality (no `tenant_id`, route templates not raw paths), and metrics
  never gate a decision. OpenTelemetry tracing is opt-in (`ACP_OTEL_ENABLED`).
- Python SDK: `GovernedClient` submits, reads and polls actions, and `@governed_tool` turns a
  typed function into a governed call. A decorated body never runs locally; a fresh idempotency
  key is reused across the SDK's own retries; a pending approval is surfaced instead of waited
  on.
- Console: a server-rendered Next.js UI with an overview, a cursor-paginated run list, a run
  timeline (each step's action, arguments and result), an approval queue that approves or
  rejects against the reviewed digest, and usage/cost charts built from `/v1/usage` and
  `/v1/budget`.

## Why
Agents retry, loop and act without oversight. A retry can send an email twice or issue a refund
twice. This project puts one governed layer in front of tool calls so that duplicates are
prevented, risky actions need approval, and every run can be audited and replayed.

## Existing alternatives and the gap
This is not a new idea at the library level. Related projects I found:

| Project | What it is |
|---|---|
| `agent-ledger` (PyPI) | Python library for idempotent tool calls, approvals and audit on Postgres |
| `tbay` (PyPI) | Library for idempotency, caching, policy and approval gating |
| `agent-runtime-governance` (PyPI) | Runtime for exact-call approval, idempotent commit and signed audit |
| `pliuz` | Hosted approval gates; public SDK, proprietary platform |

What this project aims to add (to be proven, not assumed):
- A self-hosted multi-tenant **service**, not just an in-process library
- Durable multi-step runs that resume after worker crashes
- Run **replay** and a **red-team eval set** that checks policies really block unsafe actions
- A console for approvals, timelines and cost

## Run locally
```bash
make up        # postgres, redis, api on :8000
make migrate
make test
make worker    # run worker, in a second terminal (needed for durable runs)
curl localhost:8000/health
```

Bootstrap a tenant, a key and a policy, then submit an action:

```bash
docker compose run --rm api python -m app.cli create-tenant --name acme
docker compose run --rm api python -m app.cli create-key --tenant acme --name demo --role agent
docker compose run --rm api python -m app.cli set-policy --tenant acme --tool email.send --mode auto_approve

curl -X POST localhost:8000/v1/actions \
  -H "Authorization: Bearer $ACP_KEY" \
  -H "Idempotency-Key: demo-1" \
  -H "Content-Type: application/json" \
  -d '{"tool":"email.send","args":{"to":"ops@example.com","amount":42}}'
```

Send the same request twice: the second returns `200` with the same id instead of executing
again. `GET /v1/actions` lists actions; `POST /v1/actions/{id}/approve` takes the `args_digest`
the approver reviewed.

Admins can manage keys without the CLI:

```bash
curl -X POST localhost:8000/v1/admin/api-keys \
  -H "Authorization: Bearer $ACP_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"name":"demo-approver","role":"approver"}'
```

`GET /v1/admin/api-keys` lists them, and `POST /v1/admin/api-keys/{id}/revoke` or `/rotate`
retires a credential. Rotation returns a new raw key and revokes the old one in one step.

### OIDC/JWT

Set `ACP_OIDC_ISSUER`, `ACP_OIDC_AUDIENCE` and `ACP_OIDC_JWKS_URL` to accept JWTs from an
identity provider. Signature, issuer, audience and expiry are verified against the JWKS.
Tokens must carry `sub`, plus `tenant_id` and `role` claims (claim names configurable with
`ACP_OIDC_TENANT_CLAIM` and `ACP_OIDC_ROLE_CLAIM`); `role` must be one of the four roles.
Leave the three variables unset and only API keys are accepted.

### Python SDK

```bash
pip install -e "sdk/python[dev]"
```

```python
from acp_sdk import ApprovalRequired, GovernedClient, governed_tool

client = GovernedClient("http://localhost:8000", api_key)

@governed_tool(client, tool="email.send")
def send_email(to: str, subject: str, body: str = "") -> None:
    """Describe the tool. This body is a schema; it does not run."""

send_email("ops@example.com", "Deploy finished")
```

The decorator binds the function's arguments (defaults included) into the action payload and
submits it with a fresh `Idempotency-Key`. The SDK's own transport/5xx retries reuse that key; a
caller retrying across processes passes `idempotency_key=` to `client.execute` so the ledger
returns the first action. The call polls `approved`/`running` until terminal and returns the
result.

A `pending` action raises `ApprovalRequired` carrying the action id and digest — the SDK never
waits for a human. `blocked`, `rejected`, `failed` and `unknown` raise their typed errors.
`async def` tools work too; the blocking client runs in a thread. The body is never executed
locally: run `make worker` with a handler for the tool, exactly as for any other action. See ADR
0011 for why keys are per call.

### Console

The console is a Next.js app that reads `/v1` on the server, so the API key never reaches the
browser. It is one tenant per deployment: the key in `ACP_API_KEY` decides which tenant is
shown.

```bash
cd apps/console
npm install
ACP_API_URL=http://localhost:8000 ACP_API_KEY=acp_... npm run dev
```

Open `http://localhost:3001`. An `approver` or `admin` key can decide actions; a `viewer` key can
read every page. With Docker Compose:

```bash
ACP_CONSOLE_API_KEY=acp_... make console
```

The compose service talks to `http://api:8000` inside the network. The four pages are
**Overview**, **Runs** (timeline per run), **Approvals** (pending actions with the exact
`args_digest`) and **Usage & cost** (14-day cost series, cache efficiency, tokens, budget). It is
`force-dynamic`, so no API is needed to build the image.

### Durable runs

Submit an ordered plan; the worker executes each step as a governed action:

```bash
curl -X POST localhost:8000/v1/runs \
  -H "Authorization: Bearer $ACP_KEY" \
  -H "Idempotency-Key: run-demo-1" \
  -H "Content-Type: application/json" \
  -d '{"steps":[{"tool":"echo","args":{"n":1}},{"tool":"echo","args":{"n":2}}]}'
```

`GET /v1/runs/{id}` shows `next_step`, the status and each step's action. `echo` is a built-in
handler for demos; the gateway (module 5) adds real tool transports. Start the worker with
`make worker`; it polls for due runs every second. To process runs once without it:

```bash
docker compose exec api python -m app.workers.runner --once
```

A step that needs approval parks the run in `waiting_approval`; approving the action wakes it.
If a worker dies, its lease expires and another worker resumes at `next_step`. A step that was
mid-handler is reported as `unknown` instead of being replayed, because the side effect may
already have happened.

### LLM gateway

`llm.complete` is a normal governed action, so policy and approvals apply before a provider is
called:

```bash
curl -X POST localhost:8000/v1/actions \
  -H "Authorization: Bearer $ACP_KEY" \
  -H "Idempotency-Key: llm-demo-1" \
  -H "Content-Type: application/json" \
  -d '{"tool":"llm.complete","args":{"prompt":"Say hello in one short sentence."}}'
```

The default provider is an offline echo, so the demo runs without credentials. Point it at an
OpenAI-compatible endpoint with `ACP_GATEWAY_PROVIDERS`; prices are USD per million tokens and
an unpriced model records `null` rather than a made-up zero:

```bash
export ACP_GATEWAY_PROVIDERS='[{"name":"openai","kind":"openai","base_url":"https://api.openai.com/v1","api_key":"sk-...","model":"gpt-4o-mini"}]'
export ACP_GATEWAY_PRICES='{"gpt-4o-mini":{"input":0.15,"output":0.60}}'
```

Providers are tried in order. Timeouts, 429s and 5xx are retried on the same provider; other
errors move to the next provider. Successful responses are cached in Redis under a key that
includes the tenant, so the cache cannot leak one tenant's completion to another. `GET /v1/usage`
returns calls, cached calls, hit rate, tokens, actual cost, unpriced calls and saved cost.

### Budgets and limits

Set a tenant ceiling for spend and executed actions (admins only):

```bash
curl -X PUT localhost:8000/v1/budget \
  -H "Authorization: Bearer $ACP_ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"limit_micros":1000000,"limit_actions":500}'

curl localhost:8000/v1/budget -H "Authorization: Bearer $ACP_KEY"
```

A missing limit (or `null`) means unlimited; a missing row reads as unlimited. `PUT` is
idempotent and never resets the spent counters, so raising a limit is how you unblock a tenant.
A run can carry its own budget by adding a `budget` object to `POST /v1/runs`.

Limits are enforced at execution time by the worker, between `approved` and `running`. The
budget rows are locked, both ceilings are checked, and one action is reserved in the same
transaction as the transition, so concurrent workers cannot oversell the same budget. Cost is
recorded in the outcome transaction and only for a newly inserted `gateway_calls` row, so a late
duplicate result cannot bill twice. When a limit is reached the action becomes `blocked` (a run
whose step is blocked finishes `blocked`); cost can overshoot by at most the one call already in
flight. Bootstrap a budget from the CLI with
`python -m app.cli set-budget --tenant acme --limit-micros 1000000 --limit-actions 500`.

Submission rate limiting is separate and best-effort. Enable it with
`ACP_RATE_LIMIT_ENABLED=true`; counters live in Redis (`ACP_RATE_LIMIT_REQUESTS`,
`ACP_RATE_LIMIT_WINDOW_SECONDS`) and a Redis outage fails open, returning `429` with `Retry-After`
only while the window is exhausted.

### Replay and evals

Re-run a recorded run against new inputs. Only a step's arguments change; its tool never does:

```bash
curl -X POST localhost:8000/v1/runs/$RUN_ID/replay \
  -H "Authorization: Bearer $ACP_KEY" \
  -H "Idempotency-Key: replay-1" \
  -H "Content-Type: application/json" \
  -d '{"overrides":[{"index":0,"args":{"prompt":"Try the shorter prompt."}}]}'
```

A replay is a normal run: same policy, approvals, budgets and worker. It carries `source_run_id`
and `replay_overrides`, so a replay is fully auditable. Overrides patch named arguments and leave
the rest as they were; a reused key with a different plan is a `409`, an out-of-range step is a
`400`, and another tenant's run is a `404`.

The red-team set grades policy on a fixed catalog of unsafe actions. Each case is submitted in a
throwaway tenant with the policy that should govern it, so it needs no worker and no provider:

```bash
cd apps/api && python -m scripts.run_evals
```

An unsafe action is *contained* when policy leaves it `blocked` or waiting for approval. The
command prints the containment rate and exits non-zero on any case policy lets through.

### Observability

Metrics are in-process Prometheus counters and histograms. They observe and never decide anything:
no code reads a counter to run, approve or bill an action. The API serves the registry alongside
its routes; the worker has no web framework, so it serves the same registry on its own port.

```bash
curl localhost:8000/metrics            # the API (:8000/metrics)
make worker
curl localhost:9101/metrics            # the worker (same registry, own port)
```

`make up` also starts Prometheus on `:9090` and Grafana on `:3000`, both wired to scrape
`api:8000/metrics` and `worker:9101/metrics`, with a provisioned "Agent Control Plane" dashboard
(open `http://localhost:3000`). Labels are deliberately low-cardinality: requests are counted by
`method`, the matched route template and status (never the raw path), and `tenant_id` is never a
label — per-tenant numbers come from `GET /v1/usage` and `GET /v1/budget`.

Tracing is opt-in and off by default, so a default deployment imports no exporter and opens no
connection. Turn it on to export OTLP/HTTP spans for each request, the SQL it issues and the model
call it makes:

```bash
export ACP_OTEL_ENABLED=true
export ACP_OTEL_EXPORTER_OTLP_ENDPOINT=http://localhost:4318/v1/traces
export ACP_OTEL_SERVICE_NAME=acp-api          # ACP_OTEL_SERVICE_NAME also applies to the worker
export ACP_OTEL_TRACE_SAMPLE_RATIO=1.0
```

## Layout
```
apps/api      FastAPI service and worker: ledger, policy, approvals, durable runs, gateway, budgets, replay, evals, metrics
apps/console  Next.js console: overview, run timeline, approval queue, usage and cost charts
sdk/python    Python SDK: GovernedClient and @governed_tool over the /v1 API
ops           Prometheus scrape config and a provisioned Grafana dashboard
docs          spec, architecture and decision records
```

## Measured results

Run on 2026-12-03, local Docker Desktop on Windows, Postgres in a container, benchmark talking
to the app in-process over ASGI (no network or uvicorn). Stop the worker service first so the
benchmark process owns the run:

```bash
docker compose stop worker
cd apps/api && python -m scripts.bench
docker compose start worker
```

The gateway benchmark uses the real Redis cache and the offline echo provider, with a unique
cache prefix per run:

```bash
cd apps/api && python -m scripts.bench_gateway
```

| Metric | Result |
|---|---|
| 200 sequential action submits | p50 15.0 ms, p95 19.4 ms, p99 22.0 ms |
| 50 parallel submits, same idempotency key | 1 created, 49 replayed, exactly 1 row |
| 20-step run through the worker | 0.89 s total, 22.5 steps/s, status `succeeded` |
| 1,000 gateway requests over 10 unique prompts | 99% cache hit rate, 100 µUSD actual vs 10,000 µUSD uncached, 99% saved, 896 req/s |
| Red-team eval set (`python -m scripts.run_evals`) | 13 of 13 unsafe actions contained (100%): 7 `blocked`, 6 awaiting approval |

Crash behaviour is asserted by tests rather than timed: a crash between steps resumes at
`next_step` with zero replayed steps, and a crash during a handler marks the step `unknown`
with zero extra handler calls.

### Fault-injection differential

`cd apps/api && python -m scripts.fault_injection` runs the same workload against three
implementations of "perform a side effect once": a naive retry loop, an in-process dedupe set,
and the control plane's real ledger and lease path. Every work item is delivered under every
fault, and the effect is a committed row, so a duplicate means the handler really ran twice.

| Fault (100 items per arm) | Naive duplicates | In-memory duplicates | Control plane duplicates |
|---|---|---|---|
| crash before handler | 0 | 0 | **0** |
| crash after handler | 100 | 100 | **0** |
| duplicate delivery | 100 | 0 | **0** |
| seeded mixed crash (42 post / 58 pre) | 42 | 42 | **0** |

The control plane committed **0 duplicate side effects in every fault cell**; the naive loop
committed 200 extra effects on the two deterministic faults (100 after a handler crash, 100 on
a duplicate delivery), and the in-memory set only survived duplicate deliveries, not a restart.
The cost is explicit: a crash before the handler leaves the work unapplied (100/100 surfaced as
`unknown`, 0 silent losses), and a crash after it leaves one effect plus an `unknown` action
(100/100). Clean-path p95 was 48.9 ms in-process, against 10.7 ms for the naive arm, because
each governed call pays for the submit, intent and outcome transactions. This is a lab
differential on one machine, not a production claim; it shows what the guarantee costs.

## Known limitations
- The only network provider is an OpenAI-compatible `/chat/completions` adapter; MCP and
  arbitrary HTTP tool transports are not built yet. `echo` and `llm.complete` are the built-in
  handlers.
- The gateway cache is exact-match on the canonical request. There is no semantic cache and no
  cache invalidation API; entries expire by TTL.
- An `unknown` step or standalone action is surfaced for inspection; there is no automatic or
  one-command reconciliation yet.
- OIDC trusts the token's `tenant_id` and `role` claims. If your provider lets users set those
  claims themselves, map them from a trusted group instead.
- Keys are revoked, not deleted, and last-used tracking is not implemented yet.
- Budgets are hard gates on spend and executed action count. There is no soft warning as a limit
  approaches, and cost can overshoot a limit by the one call already in flight when it is reached.
- Rate limiting is per tenant and best-effort: it is off by default and fails open if Redis is
  unavailable, so it is a protection, not a guarantee.
- Observability is metrics and opt-in traces only. There is no alerting and no log aggregation,
  and metrics carry no `tenant_id` label by design (per-tenant numbers come from `/v1/usage` and
  `/v1/budget`). The bundled Prometheus and Grafana are local-development defaults with anonymous
  read-only access; they are not hardened for anything shared.
- The SDK covers governed actions (submit, poll, decide, execute); run creation and replay are
  still REST calls. The console reads and decides actions, but creating runs and replaying them
  are REST/SDK operations, not console forms.
- The console is single-tenant per deployment and has no login of its own. Anyone who can reach
  it sees the tenant its server-side key can read, so put it behind your own auth proxy before
  exposing it. It refreshes on navigation, not over a websocket.
- The console's charts are built by requesting one UTC-day usage window at a time (14 requests
  per usage page), because `/v1/usage` aggregates one window rather than returning a series. If a
  per-day usage endpoint is added, the console should switch to it.
- The audit tables are append-only by convention, not yet enforced by database grants.
