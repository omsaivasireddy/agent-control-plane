# Agent Control Plane

A self-hosted, multi-tenant control plane for LLM agents. It sits between an agent and its tools
and makes tool calls exactly-once, budgeted, approvable and replayable.

> Status: early build. See `docs/spec.md` for scope and build order.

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

## Layout
```
apps/api      FastAPI service
apps/console  Next.js console (later)
sdk/python    Python SDK (later)
docs          spec and decision records
```

## Known limitations
To be filled in as modules land.
