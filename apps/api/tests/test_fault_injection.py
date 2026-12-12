"""The fault-injection differential asserts the invariant, not an interleaving.

The control plane must never commit a second side effect for one work item, under duplicate
deliveries or a crash at either point. The naive and in-memory arms exist to show what the
invariant costs: the naive loop duplicates, and the in-memory set only survives until a restart.
"""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scripts.fault_injection import (
    Arm,
    Fault,
    _crash_point,
    create_bench_tenant,
    drop_effects_table,
    run_experiment,
)

SessionFactory = async_sessionmaker[AsyncSession]


async def test_control_plane_never_duplicates_and_surfaces_unknowns(
    db: SessionFactory,
) -> None:
    tenant_id = await create_bench_tenant(db)
    try:
        result = await run_experiment(db, tenant_id=tenant_id, items=5, seed=3)
    finally:
        await drop_effects_table(db)

    cells = {(cell.arm, cell.fault): cell for cell in result.cells}

    assert result.ok
    assert result.control_plane_duplicates == 0
    assert result.control_plane_silent_loss == 0

    # Crash before the handler: no effect, surfaced as unknown instead of retried.
    pre = cells[(Arm.CONTROL_PLANE.value, Fault.CRASH_PRE.value)]
    assert pre.duplicated_items == 0
    assert pre.no_effect_items == 5
    assert pre.unknown == 5

    # Crash after the handler: exactly one effect, and the ambiguity is surfaced.
    post = cells[(Arm.CONTROL_PLANE.value, Fault.CRASH_POST.value)]
    assert post.effects == 5
    assert post.duplicated_items == 0
    assert post.unknown == 5

    # Duplicate delivery: the unique key collapses it to one effect.
    duplicate = cells[(Arm.CONTROL_PLANE.value, Fault.DUPLICATE.value)]
    assert duplicate.effects == 5
    assert duplicate.duplicated_items == 0

    # The naive loop really does commit two effects on both of those faults.
    assert cells[(Arm.NAIVE.value, Fault.CRASH_POST.value)].duplicated_items == 5
    assert cells[(Arm.NAIVE.value, Fault.DUPLICATE.value)].duplicated_items == 5

    # In-memory dedupe is enough for duplicate deliveries, not for a restart.
    assert cells[(Arm.IN_MEMORY.value, Fault.DUPLICATE.value)].duplicated_items == 0
    assert cells[(Arm.IN_MEMORY.value, Fault.CRASH_POST.value)].duplicated_items == 5


def test_crash_mixed_is_deterministic_per_seed() -> None:
    first = [_crash_point(Fault.CRASH_MIXED, item, 7) for item in range(20)]
    second = [_crash_point(Fault.CRASH_MIXED, item, 7) for item in range(20)]
    other = [_crash_point(Fault.CRASH_MIXED, item, 8) for item in range(20)]

    assert first == second
    assert set(first) == {"intent", "handler"}
    assert first != other
