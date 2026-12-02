# Agent Control Plane

A self-hosted, multi-tenant control plane for LLM agents. It sits between an agent and its tools
and makes tool calls exactly-once, budgeted, approvable and replayable.

> Status: module 2 of 10. The idempotent ledger, policy engine, approvals and the `/v1` API
> with API-key auth work end to end. Execution, budgets, replay and the console are next.

## What works today
- `POST /v1/actions` with an `Idempotency-Key`: concurrent duplicates create exactly one action.
- Policy per tool: auto-approve, require approval, block, plus a spend cap that escalates to
  approval. No policy means require approval.
- Approvals bound to the exact arguments: a changed payload fails the digest check.
- Append-only audit of every transition, tenant-scoped reads, cursor-paginated action list.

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

## Layout
```
apps/api      FastAPI service: ledger, policy, approvals, /v1 API
apps/console  Next.js console (not started)
sdk/python    Python SDK (not started)
docs          spec, architecture and decision records
```

## Known limitations
- Approved actions are not executed yet: the gateway and workers land in modules 4 and 5.
- API keys only; OIDC/JWT and key rotation are not implemented.
- No budgets or rate limits yet (module 6); the spend cap is a per-action policy check.
- No console or SDK yet; the API is the interface.
- The audit table is append-only by convention, not yet enforced by database grants.
