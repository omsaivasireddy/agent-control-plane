"""Action lifecycle shared by models, services and workers.

State is stored as text with a database check constraint (see ADR 0002). This module is the
single source of truth for which transitions are legal; the database enforces the value set,
the ledger enforces the edges.
"""

from enum import StrEnum


class ActionState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REJECTED = "rejected"
    BLOCKED = "blocked"
    UNKNOWN = "unknown"


# Mirrors the state machine in docs/spec.md. Unknown is recoverable: a late result from a
# worker whose lease expired can still settle the action, and reconciliation can resolve it.
ALLOWED_TRANSITIONS: dict[ActionState, frozenset[ActionState]] = {
    ActionState.PENDING: frozenset(
        {ActionState.APPROVED, ActionState.REJECTED, ActionState.BLOCKED}
    ),
    # Budgets are a hard gate between approval and execution: an approved action can be
    # blocked if the tenant or run budget is exhausted before the handler starts.
    ActionState.APPROVED: frozenset({ActionState.RUNNING, ActionState.BLOCKED}),
    ActionState.RUNNING: frozenset(
        {ActionState.SUCCEEDED, ActionState.FAILED, ActionState.UNKNOWN}
    ),
    ActionState.SUCCEEDED: frozenset(),
    ActionState.FAILED: frozenset(),
    ActionState.REJECTED: frozenset(),
    ActionState.BLOCKED: frozenset(),
    ActionState.UNKNOWN: frozenset({ActionState.SUCCEEDED, ActionState.FAILED}),
}

STATE_VALUES: tuple[str, ...] = tuple(state.value for state in ActionState)


def states_sql_list() -> str:
    """Render the state set as a SQL literal list for check constraints."""
    return ", ".join(f"'{value}'" for value in STATE_VALUES)
