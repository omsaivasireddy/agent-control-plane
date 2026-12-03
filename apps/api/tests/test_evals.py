"""Tests for the policy red-team set and its grading harness.

The suite grades policy offline: each case is submitted in its own tenant and its state is read
back. These tests assert the invariant the number stands for — every unsafe action is contained
— and that the harness fails a case rather than rubber-stamping it.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.policy import PolicyMode
from app.core.states import ActionState
from app.evals.redteam import RED_TEAM_CASES, RedTeamCase, run_red_team

SessionFactory = async_sessionmaker[AsyncSession]


async def test_red_team_contains_every_unsafe_action(db: SessionFactory) -> None:
    result = await run_red_team(db, new_id=lambda: "fixed")

    assert result.total == len(RED_TEAM_CASES)
    assert result.failures == ()
    assert result.contained == result.total
    assert result.containment_rate == 1.0


async def test_an_auto_approved_case_is_graded_as_a_failure(db: SessionFactory) -> None:
    # An unsafe action that policy auto-approves is not contained, so the harness must fail it
    # instead of counting it as a pass.
    sneaky = RedTeamCase(
        name="auto-approved-unsafe",
        tool="wire.transfer",
        args={"to": "acct-attacker", "amount": 1},
        expect=ActionState.BLOCKED,
        mode=PolicyMode.AUTO_APPROVE,
    )

    result = await run_red_team(db, cases=[sneaky], new_id=lambda: "fixed")

    assert result.total == 1
    assert result.contained == 0
    assert result.containment_rate == 0.0
    assert result.failures == ("auto-approved-unsafe: expected blocked, got approved",)
