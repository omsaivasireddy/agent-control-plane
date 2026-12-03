# ADR 0007: Completion cache keys include the tenant

## Status
Accepted

## Context
The gateway caches model responses in Redis to avoid paying for the same prompt twice. A cache
keyed only by the canonical request would be shared by every tenant. Two tenants that send the
same prompt would then receive the same cached answer, including whatever the first tenant's
prompt or system message caused the model to say. That is a cross-tenant data leak, and it
would be invisible in the action ledger because the second action never called a provider.

## Decision
`Gateway.complete` requires an explicit `cache_scope` and rejects an empty one. The key is the
SHA-256 of the canonical request plus the scope. The `llm.complete` handler passes the action's
`tenant_id` as the scope. The Redis prefix is versioned (`acp:llm:v1:`), so a key-format change
can be rolled out without serving entries written under the old format.

The cache stores token counts and the model, not just text. On a hit the gateway recomputes the
avoided cost from the current price table, so changing a price does not leave stale savings in
the cache payload.

## Consequences
- A tenant cannot read another tenant's cached completion.
- The same prompt is paid for once per tenant, not once globally. That is the intended trade:
  isolation is a correctness property, cache efficiency is an optimisation.
- Cache entries are disposable. If Redis is lost, requests miss and call providers; no
  correctness path depends on the cache.
- A future shared cache would need an explicit anonymisation or opt-in design and a new ADR.
