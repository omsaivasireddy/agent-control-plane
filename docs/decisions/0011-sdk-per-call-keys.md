# ADR 0011: The SDK decorator is a schema and every call gets a fresh key

## Status
Accepted

## Context
The Python SDK is the first convenience layer over `POST /v1/actions`. Two choices there are
hard to reverse once agents depend on them:

1. **What idempotency key does a decorated call use?** Deriving it from `tool + args` looks
   attractive: two identical calls collapse into one action for free. But it also collapses two
   *intentional* identical calls — sending the same email twice, retrying a payment on purpose,
   issuing two identical refunds — into a single execution, silently dropping one unit of work.
   The ledger's dedupe exists to absorb retries, not to decide that a caller's second request did
   not happen.
2. **Does the decorated function body run locally?** If it does, the SDK becomes a second
   execution path that bypasses policy, budgets and the audit trail. The control plane would no
   longer be the only place a tool runs, which breaks the project's core invariant.

## Decision
**`@governed_tool` is a typed schema, not a local implementation.** The decorated body is never
called. Its signature is bound with `inspect.signature`, defaults are applied, the arguments are
required to be JSON-serializable, and the resulting dict is submitted as a governed action. The
worker executes it through the same handler registry as any other action.

**Every invocation gets a fresh idempotency key, and a retry of that invocation reuses it.**

- `GovernedClient.submit_action` generates `uuid4().hex` when the caller omits a key.
- `GovernedClient.execute` generates the key once and passes it through every internal retry
  (transport errors and 5xx). It never regenerates a key inside one logical call, because that
  would turn a safe retry into a second action.
- A caller that wants to retry across process boundaries passes `idempotency_key=` explicitly.
  That key should identify the logical operation, so the retry returns the first action instead
  of creating another one.
- `execute` never waits for a human: a `pending` action raises `ApprovalRequired` with the action
  id and the digest an approver must review. `approved` and `running` are polled until terminal
  or until `wait_seconds` expires; `blocked`, `rejected`, `failed` and `unknown` raise typed
  errors that carry the action.

The client is synchronous. A decorated `async def` runs the blocking submit-and-poll work in a
worker thread with `asyncio.to_thread`, so an async agent's event loop is not blocked.

## Consequences
- Two legitimate identical calls produce two actions; a retry of one logical call produces one.
  Deduplication across attempts is a caller decision expressed through an explicit key, never an
  accident of arguments.
- The SDK cannot execute a tool outside the control plane. Policy, approvals, budgets and audit
  apply to a decorated call exactly as they apply to a hand-written HTTP request.
- A decorated function is a declaration: its body exists for editors, type checkers and
  documentation, and calling it has no local side effects beyond the governed action.
- `unknown` is terminal to the SDK. It is surfaced as an error for reconciliation, never polled
  into a decision or replayed automatically.
- Asynchronous callers pay one thread hop per governed call. That is acceptable for a call that
  already crosses the network and may wait on a worker; it can become a native async client later
  without changing the wire semantics.
