"""Run lifecycle: the durable unit that groups actions into ordered steps.

Runs use the same rules as actions: text plus a database check constraint (ADR 0002) and one
place that knows the legal edges. The worker and the API both go through these transitions.
"""

from enum import StrEnum


class RunState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELED = "canceled"
    UNKNOWN = "unknown"


ALLOWED_RUN_TRANSITIONS: dict[RunState, frozenset[RunState]] = {
    RunState.PENDING: frozenset({RunState.RUNNING, RunState.CANCELED}),
    # A worker that dies leaves the run running until its lease expires; another worker claims
    # it and decides per step whether to continue, fail or report unknown.
    RunState.RUNNING: frozenset(
        {
            RunState.WAITING_APPROVAL,
            RunState.SUCCEEDED,
            RunState.FAILED,
            RunState.BLOCKED,
            RunState.UNKNOWN,
        }
    ),
    RunState.WAITING_APPROVAL: frozenset(
        {RunState.RUNNING, RunState.FAILED, RunState.CANCELED}
    ),
    RunState.SUCCEEDED: frozenset(),
    RunState.FAILED: frozenset(),
    RunState.BLOCKED: frozenset(),
    RunState.CANCELED: frozenset(),
    RunState.UNKNOWN: frozenset(),
}

RUN_STATE_VALUES: tuple[str, ...] = tuple(state.value for state in RunState)

# States a run can be in while it still has work to do.
ACTIVE_RUN_STATES: tuple[str, ...] = (
    RunState.PENDING.value,
    RunState.RUNNING.value,
    RunState.WAITING_APPROVAL.value,
)


def run_states_sql_list() -> str:
    """Render the run state set as a SQL literal list for check constraints."""
    return ", ".join(f"'{value}'" for value in RUN_STATE_VALUES)
