"""Replay: re-run a recorded run's plan against new inputs.

A replay is a normal run. It copies the source plan, applies per-step argument patches (a new
prompt or model, for example) and creates a new run that records the source it came from.
Policy, approvals, budgets, checkpoints and audit all apply unchanged, so a replay is governed
exactly like the run it came from. A step's tool is never changed: a replay varies the inputs,
not the capability, so it cannot be used to smuggle in a different tool.
"""

import uuid
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.runs import CreateRunResult, create_run, load_run


def apply_overrides(
    plan: Sequence[Mapping[str, Any]],
    overrides: Mapping[int, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Copy the plan with per-step argument patches merged over each step's args."""
    result: list[dict[str, Any]] = []
    for index, step in enumerate(plan):
        args = dict(step.get("args", {}))
        patch = overrides.get(index)
        if patch:
            for key, value in patch.items():
                args[key] = value
        result.append({"tool": step["tool"], "args": args})
    return result


def overrides_record(
    overrides: Mapping[int, Mapping[str, Any]],
) -> dict[str, Any] | None:
    """A stable record of what the replay changed, for the audit trail. ``None`` means none."""
    if not overrides:
        return None
    return {
        "steps": [
            {"index": index, "args": dict(args)}
            for index, args in sorted(overrides.items())
        ]
    }


async def replay_run(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    source_run_id: uuid.UUID,
    idempotency_key: str,
    actor: str,
    overrides: Mapping[int, Mapping[str, Any]] | None = None,
    limit_micros: int | None = None,
    limit_actions: int | None = None,
) -> CreateRunResult:
    """Create a governed run that re-plays ``source_run_id`` with new step inputs.

    Raises ``RunNotFound`` if the source is not this tenant's, ``ValueError`` if an override
    targets a step the source does not have, and ``RunIdempotencyConflict`` on a reused key
    with a different plan -- the same errors as ``create_run``.
    """
    source = await load_run(session, tenant_id=tenant_id, run_id=source_run_id)
    patches: dict[int, Mapping[str, Any]] = dict(overrides or {})
    for index in patches:
        if index < 0 or index >= len(source.plan_json):
            raise ValueError(
                f"step override index {index} is out of range for a run with "
                f"{len(source.plan_json)} steps"
            )
    plan = apply_overrides(source.plan_json, patches)
    return await create_run(
        session,
        tenant_id=tenant_id,
        steps=plan,
        idempotency_key=idempotency_key,
        actor=actor,
        limit_micros=limit_micros,
        limit_actions=limit_actions,
        source_run_id=source.id,
        replay_overrides=overrides_record(patches),
    )
