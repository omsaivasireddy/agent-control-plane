# AGENTS.md

Rules for any agent or human changing this repo. Read this file, `docs/spec.md` and
`docs/architecture.md` before writing code. If a rule here blocks a task, change the rule in a
dedicated commit with an ADR; do not work around it.

## What this is

A self-hosted, multi-tenant control plane that sits between LLM agents and their tools. It makes
tool calls idempotent, policy-checked, approvable and replayable. Postgres is the source of
truth. Redis is never used for correctness.

Build order is fixed by `docs/spec.md`. Do not start a module before the one before it has tests.

## Invariants (never break these)

1. **One unit of work per state change.** Service functions accept an `AsyncSession` and never
   commit. The caller commits exactly once. `get_session` yields a session; the router owns the
   commit.
2. **Idempotency is a database constraint.** `UNIQUE (tenant_id, idempotency_key)` plus
   `INSERT ... ON CONFLICT DO NOTHING`. Never implement duplicate detection with
   select-then-insert, and never execute a tool before the insert wins.
3. **Reused keys are conflicts, not cache hits.** Same key with a different tool or
   `args_digest` raises `IdempotencyConflict`. Never silently return the old action.
4. **Every state change writes an audit row.** `action_events` is append-only: no `UPDATE`, no
   `DELETE`, no backfill that rewrites history. The event is written in the same transaction as
   the state change.
5. **Transitions go through `transition_action`.** Never assign `action.state` directly from a
   router, worker or script. Legal edges live in `app/core/states.py`.
6. **Approval binds content.** An approval covers a tool name and the canonical argument digest.
   Recompute the digest server-side with `digest_args`; never trust a digest sent by a client.
7. **Tenant scope on every query.** Every read and write filters `tenant_id`. UUIDs are not
   authorization. Only admin endpoints and the worker's claim queries (`claim_next_run`,
   `claim_next_action`, `reconcile_stale_actions`) may cross tenants, and they must say so
   explicitly; the worker never returns a row to a caller. Any other cross-tenant query needs
   an ADR first.
8. **No secrets in code.** Configuration comes from `ACP_*` environment variables via
   `app/core/config.py`. Do not read `os.environ` anywhere else.
9. **No feature without tests.** Every module ships with tests; concurrency and crash behaviour
   get their own tests. A PR that only adds code is incomplete.
10. **Policy is evaluated once per action.** The decision is snapshotted on the row
    (`policy_mode`, `policy_reason`). A duplicate submit or retry never re-evaluates policy, so
    an edited policy cannot silently change an existing action.

## Layering

```
routers/  -> services/ -> models/ -> core/
workers/  -> services/ -> models/ -> core/
```

- `routers/` validate input, resolve the caller and map errors to HTTP. No business rules.
- `services/` own transactions, policy, locking and audit. This is the only place state changes.
- `models/` are persistence only: columns, constraints, relationships. No I/O, no policy.
- `core/` is shared primitives (config, db, digest, states). It must not import `services` or
  `routers`.
- `workers/` call services and must be safe to run twice.

## Database rules

- Schema changes only through Alembic. Hand-write the migration or review autogenerate output
  line by line; autogenerate does not detect check constraints, renames or data migrations.
- Every migration has a working `downgrade`. Verify `upgrade head -> downgrade -1 -> upgrade
  head` before committing.
- Run `alembic check` after model changes. "No new upgrade operations detected" is the bar.
- Migrations hardcode value lists and must not import `app.*` enums that can change later.
- UUID primary keys for aggregates; `bigint identity` for append-only event rows.
- All timestamps are `timestamptz` and produced by the database (`now()`), not by Python.
- State columns are text plus a named check constraint (ADR 0002).
- Foreign keys use `RESTRICT`; never cascade deletes into `actions` or `action_events`.
- Add the index with the query that needs it, in the same migration. No speculative indexes.
- `updated_at` is maintained by the ORM `onupdate`; do not set it by hand.

## Concurrency rules

- Row-level locking is `SELECT ... FOR UPDATE` inside `transition_action`. Do not add Redis locks
  or advisory locks without an ADR.
- Never hold a database transaction open across a network call to a tool handler. Persist the
  intent (`running`), commit, then execute; record the outcome in a new transaction.
- Assume every worker can die at any point. A row left in `running` is not success.
- A run is owned through a lease (`locked_by`, `lease_expires_at`), never through an in-memory
  flag. A worker must verify it still owns the lease before every step and before recording an
  outcome. Never re-execute a step whose action is `running`; move it to `unknown` and surface
  it for reconciliation.
- Advance a run's checkpoint in the same transaction that records the step's outcome. If they
  can drift, a crash will either replay a step or skip one.
- Never use `sleep` in tests to create a race. Use `asyncio.gather` with separate sessions.
- Crash tests simulate death with an exception or by expiring `lease_expires_at` directly;
  they never wait for a real timeout.

## Testing rules

- Tests run against real Postgres, not SQLite and not a mocked session.
- Database tests get a clean slate per test (`TRUNCATE ... RESTART IDENTITY CASCADE`).
- Name tests for behaviour: `test_parallel_duplicate_submits_insert_one_action`.
- Every concurrency test asserts the invariant, not the interleaving: exactly one created row,
  exactly one audit row, one winner.
- The suite must pass from a fresh clone with `make up && make migrate && make test`.
- Do not weaken a test to make it pass. If behaviour is wrong, fix the behaviour.

## API rules

- Version everything under `/v1`.
- JSON in, JSON out, `snake_case`.
- Every endpoint resolves a `Principal` via `get_principal` or `require_roles`. Tenant identity
  never comes from the request body or a caller-supplied header.
- Roles: `agent` submits, `approver` decides, `admin` does both and manages keys, `viewer`
  reads.
- Two credential types: `acp_` API keys (hash lookup) and OIDC/JWT (verified against JWKS).
  Never add a third path that skips `get_principal`.
- Key administration is tenant-scoped: create, list, revoke and rotate only rows whose
  `tenant_id` is the admin's. Revoke is a timestamp; never delete a key row.
- `POST /v1/actions` requires `Idempotency-Key`. Missing key is a 400, not a generated key.
- Decisions must echo the `args_digest` the approver saw; the server compares it to the stored
  digest. Never trust a client-supplied digest as proof of anything.
- Map errors deliberately: `IdempotencyConflict`, `InvalidTransition` and
  `ApprovalDigestMismatch` -> 409; `ActionNotFound` -> 404; invalid input -> 400.
- Never return another tenant's row, including in error messages.
- Never log a raw API key. Only the hash is stored; the raw value is printed once by the CLI.

## Performance rules

- List endpoints paginate with keyset pagination (`created_at, id`), not `OFFSET`.
- Select only the columns a response needs; avoid loading JSONB payloads for list views.
- Avoid N+1: use `selectinload`/`joinedload` deliberately, and test the query count when it
  matters.
- Pool sizes and timeouts come from config, not hardcoded constants.
- Measure before optimising. Record numbers in the README when a claim is made.

## Docs and decisions

- `docs/spec.md` is scope and build order. Change it only when scope actually changes.
- `docs/architecture.md` is the map. Update it when components or status change.
- Hard-to-reverse choices get an ADR in `docs/decisions/`. Keep it short: context, decision,
  consequences.
- Do not leave `TODO` without an issue or a line in the spec.

## Commands

```bash
make up        # postgres (pgvector), redis and api
make worker    # run worker (separate terminal; needed for durable runs)
make migrate   # alembic upgrade head in the api container
make test      # pytest; needs Postgres running and migrated
make lint      # ruff
```

Do not run the test suite while the worker is up: the suite truncates tables, and a worker
holding row locks will block it. `make up` does not start the worker for this reason.

Process every due run once (useful without the worker service):

```bash
docker compose exec api python -m app.workers.runner --once
```

Bootstrap data with the CLI (inside the api container):

```bash
python -m app.cli create-tenant --name acme
python -m app.cli create-key --tenant acme --name demo-agent --role agent
python -m app.cli set-policy --tenant acme --tool email.send --mode auto_approve
```

On Windows without `make`, use the venv directly:

```powershell
cd apps/api
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check .
```

## Definition of done

- [ ] `ruff check .` passes.
- [ ] `pytest` passes, including new tests for the behaviour.
- [ ] `alembic upgrade head` and `alembic check` are clean; downgrade works.
- [ ] Audit rows exist for every new transition.
- [ ] Tenant scoping verified on every new query.
- [ ] Docs updated if behaviour, schema or architecture changed.
- [ ] Commit is one logical change with a conventional message; CI is green.
