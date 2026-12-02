# ADR 0001: Postgres is the source of truth for action state

## Status
Accepted

## Context
Agent tool calls can be retried by the agent, the client, or a restarted worker. We need one
place that decides whether an action has already been accepted or executed.

## Decision
Store actions in Postgres with a unique constraint on (tenant_id, idempotency_key).
Use row-level locking (SELECT ... FOR UPDATE) when moving an action between states.
Redis is used only for rate limits and caches, never for correctness.

## Consequences
- Correctness survives Redis loss and worker crashes.
- Throughput is bounded by Postgres, which is acceptable for the target workload.
- Distributed locks in Redis are deliberately avoided.
