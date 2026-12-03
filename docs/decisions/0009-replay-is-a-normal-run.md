# ADR 0009: Replay is a normal run that keeps its lineage

## Status
Accepted

## Context
A run records a plan (a list of tool steps) and the outcome of each step. To debug a bad
outcome, red-team a prompt, or compare two models, we want to re-run a recorded run with
changed inputs. The tempting shortcut is a separate "replay" object or a re-execution path
that bypasses the ledger. Both would break the invariants that make this system trustworthy:
policy is evaluated once per action, approvals bind a specific argument digest, and every state
change is auditable. A replay that reused an old decision, or ran without policy, would be a
way to smuggle an unapproved call past the controls.

## Decision
A replay is an ordinary run. `POST /v1/runs/{run_id}/replay` copies the source run's plan,
applies per-step argument overrides, and calls the same `create_run` used by every other run.
It then goes through the same policy, approvals, budgets and worker path — nothing is special
about it except where it came from.

Lineage lives on the new run row:
- `runs.source_run_id` (FK to `runs.id`, `RESTRICT`) names the run that was replayed.
- `runs.replay_overrides` stores the JSONB record of what changed, for the audit trail.

Only step **arguments** are overridable; a step's **tool is never replaced**. A replay varies the
inputs to a capability, not the capability itself, so it cannot be used to call a tool the
source run never declared. Overrides patch named arguments and leave unset arguments as they
were, so `{"prompt": "new"}` on a step that also had `model` keeps `model`.

The source run id is folded into `plan_digest` **only when it is set**. Two replays of the same
plan from two different sources are therefore two units of work, while an ordinary run keeps the
same digest it had before this feature, so existing idempotency keys do not change meaning. A
reused key with a different plan is a conflict, exactly as for any other run.

## Consequences
- Replay inherits every control for free: policy is evaluated per action, dangerous steps still
  require approval, budgets still apply, and the worker treats a replayed run like any other.
- A replay is fully auditable: the new run's `action_events`/`run_events` are its own, and
  `source_run_id` plus `replay_overrides` tie it back to what it came from.
- Because the tool is fixed, a replay cannot escalate capability; the only lever is input data.
- `source_run_id` is `RESTRICT`, so a source run cannot be deleted out from under its replays.
- Replays of replays form a chain; `source_run_id` points one hop back, and the chain is walked
  by following the links.
- The red-team eval set (module 7) is graded offline at submission time, in a throwaway tenant
  per case, so measuring containment needs no worker and no provider; an unsafe action is
  "contained" when policy leaves it `blocked` or `pending`, never auto-approved.
