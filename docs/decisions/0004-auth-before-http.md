# ADR 0004: Build auth before the HTTP surface

## Status
Accepted

## Context
The original build order put auth at position 7, after runs, the gateway, budgets and replay.
But tenant identity is the input to every query and every idempotency key, and `AGENTS.md`
forbids taking a tenant id from the request body or a caller-supplied header. Without auth
there is no safe way to expose an endpoint, so modules 2 through 6 would be library-only and
nothing would be demoable or testable over HTTP.

## Decision
Move auth and the `/v1` surface to position 3, immediately after the policy engine. The first
slice is API keys only:

- `api_keys` stores a SHA-256 hash, a role and a tenant; the raw key is shown once.
- `Authorization: Bearer <key>` resolves a `Principal` (tenant, role, key id).
- Roles: `agent` (submit), `approver` (decide), `admin` (both), `viewer` (read).
- Tenants and keys are bootstrapped with `python -m app.cli`, not an unauthenticated endpoint.

OIDC/JWT stays in scope for the module, but API keys are enough to build and demo every later
module.

## Consequences
- Every endpoint can be tenant-scoped from day one; no temporary header contract to remove.
- Policy, approvals and the console get a real caller and real roles.
- Durable runs and the gateway (modules 4 and 5) now have an API to hang off.
- The spec order changes; references to module numbers in docs must be updated with it.
- API keys are a long-lived credential: hashing, revocation and rotation matter. Last-used
  tracking is deferred to observability (module 8) so authentication stays read-only.
