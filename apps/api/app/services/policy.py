"""Policy resolution: decide what happens to a submitted action.

No matching policy means require approval. An amount above the configured cap escalates an
auto-approved tool to approval; it never silently allows the spend.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import case, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.metrics import POLICY_DECISIONS
from app.core.policy import DEFAULT_AMOUNT_FIELD, DEFAULT_POLICY_MODE, PolicyMode
from app.models.policy import Policy


@dataclass(frozen=True, slots=True)
class PolicyDecision:
    mode: PolicyMode
    policy_id: uuid.UUID | None
    reason: str


async def evaluate_policy(
    session: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    tool: str,
    args: Mapping[str, Any],
) -> PolicyDecision:
    policy = (
        await session.execute(
            select(Policy)
            .where(Policy.tenant_id == tenant_id, Policy.tool.in_([tool, "*"]))
            .order_by(case((Policy.tool == tool, 0), else_=1))
            .limit(1)
        )
    ).scalar_one_or_none()

    if policy is None:
        POLICY_DECISIONS.labels(DEFAULT_POLICY_MODE.value).inc()
        return PolicyDecision(
            mode=DEFAULT_POLICY_MODE,
            policy_id=None,
            reason="no policy configured",
        )

    mode = PolicyMode(policy.mode)
    reason = f"policy {policy.id} mode={mode.value}"

    if policy.max_amount is not None and mode is not PolicyMode.BLOCK:
        amount_field = DEFAULT_AMOUNT_FIELD
        if isinstance(policy.rules_json, dict):
            amount_field = str(policy.rules_json.get("amount_field", DEFAULT_AMOUNT_FIELD))
        amount = _extract_amount(args, amount_field)
        if amount is None:
            mode = PolicyMode.REQUIRE_APPROVAL
            reason = f"policy {policy.id}: amount field {amount_field!r} missing or invalid"
        elif amount > policy.max_amount:
            mode = PolicyMode.REQUIRE_APPROVAL
            reason = f"policy {policy.id}: amount {amount} exceeds cap {policy.max_amount}"

    POLICY_DECISIONS.labels(mode.value).inc()
    return PolicyDecision(mode=mode, policy_id=policy.id, reason=reason)


def _extract_amount(args: Mapping[str, Any], field: str) -> Decimal | None:
    raw = args.get(field)
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return None
    return value if value.is_finite() else None
