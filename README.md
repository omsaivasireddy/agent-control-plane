# Agent Control Plane

A self-hosted, multi-tenant control plane for LLM agents. It sits between an agent and its tools
and makes tool calls idempotent, policy-checked, approvable and replayable.

> Status: module 4 of 10. The idempotent ledger, policy engine, approvals, `/v1` API with
> API-key and OIDC auth, and durable runs that resume after a worker crash work end to end.
> The gateway, budgets, replay and the console are next.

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

## Layout
```
apps/api      FastAPI service and run worker: ledger, policy, approvals, durable runs
apps/console  Next.js console (not started)
sdk/python    Python SDK (not started)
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

| Metric | Result |
|---|---|
| 200 sequential action submits | p50 15.0 ms, p95 19.4 ms, p99 22.0 ms |
| 50 parallel submits, same idempotency key | 1 created, 49 replayed, exactly 1 row |
| 20-step run through the worker | 0.89 s total, 22.5 steps/s, status `succeeded` |

Crash behaviour is asserted by tests rather than timed: a crash between steps resumes at
`next_step` with zero replayed steps, and a crash during a handler marks the step `unknown`
with zero extra handler calls.

## Known limitations
- The worker executes in-process handlers only (`echo` is built in). Real tool transports,
  retries, caching and cost metering are module 5.
- An `unknown` step is surfaced for inspection; there is no automatic or one-command
  reconciliation yet.
- OIDC trusts the token's `tenant_id` and `role` claims. If your provider lets users set those
  claims themselves, map them from a trusted group instead.
- Keys are revoked, not deleted, and last-used tracking is not implemented yet.
- No budgets or rate limits yet (module 6); the spend cap is a per-action policy check.
- No console or SDK yet; the API is the interface.
- The audit tables are append-only by convention, not yet enforced by database grants.
