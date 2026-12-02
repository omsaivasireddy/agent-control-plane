import uuid
from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.models.policy import Policy
from app.models.tenant import Tenant
from app.services.policy import evaluate_policy

SessionFactory = async_sessionmaker[AsyncSession]


async def _tenant(db: SessionFactory) -> uuid.UUID:
    async with db() as session:
        tenant = Tenant(name="acme")
        session.add(tenant)
        await session.commit()
        return tenant.id


async def _policy(
    db: SessionFactory,
    tenant_id: uuid.UUID,
    tool: str,
    mode: PolicyMode,
    max_amount: Decimal | None = None,
    rules_json: dict | None = None,
) -> None:
    async with db() as session:
        session.add(
            Policy(
                tenant_id=tenant_id,
                tool=tool,
                mode=mode.value,
                max_amount=max_amount,
                rules_json=rules_json or {},
            )
        )
        await session.commit()


async def test_no_policy_requires_approval(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="email.send", args={"amount": 1}
        )
    assert decision.mode is PolicyMode.REQUIRE_APPROVAL
    assert decision.policy_id is None


async def test_exact_tool_beats_wildcard(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "*", PolicyMode.BLOCK)
    await _policy(db, tenant_id, "email.send", PolicyMode.AUTO_APPROVE)

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="email.send", args={}
        )
    assert decision.mode is PolicyMode.AUTO_APPROVE


async def test_wildcard_is_the_default(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "*", PolicyMode.BLOCK)

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={}
        )
    assert decision.mode is PolicyMode.BLOCK


async def test_amount_over_cap_escalates_to_approval(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "refund.issue", PolicyMode.AUTO_APPROVE, Decimal("100.00"))

    async with db() as session:
        small = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={"amount": 50}
        )
        large = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={"amount": 150}
        )
    assert small.mode is PolicyMode.AUTO_APPROVE
    assert large.mode is PolicyMode.REQUIRE_APPROVAL
    assert "exceeds cap" in large.reason


async def test_missing_amount_with_cap_requires_approval(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "refund.issue", PolicyMode.AUTO_APPROVE, Decimal("100.00"))

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={"amount": "not-a-number"}
        )
    assert decision.mode is PolicyMode.REQUIRE_APPROVAL


async def test_block_mode_ignores_the_cap(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "wire.transfer", PolicyMode.BLOCK, Decimal("100.00"))

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="wire.transfer", args={"amount": 1}
        )
    assert decision.mode is PolicyMode.BLOCK


async def test_amount_field_is_configurable(db: SessionFactory) -> None:
    tenant_id = await _tenant(db)
    await _policy(
        db,
        tenant_id,
        "refund.issue",
        PolicyMode.AUTO_APPROVE,
        Decimal("100.00"),
        rules_json={"amount_field": "total"},
    )

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={"total": 500}
        )
    assert decision.mode is PolicyMode.REQUIRE_APPROVAL


@pytest.mark.parametrize("bad_amount", [True, "NaN", None])
async def test_invalid_amounts_never_auto_approve(
    db: SessionFactory, bad_amount: object
) -> None:
    tenant_id = await _tenant(db)
    await _policy(db, tenant_id, "refund.issue", PolicyMode.AUTO_APPROVE, Decimal("100.00"))

    async with db() as session:
        decision = await evaluate_policy(
            session, tenant_id=tenant_id, tool="refund.issue", args={"amount": bad_amount}
        )
    assert decision.mode is PolicyMode.REQUIRE_APPROVAL
