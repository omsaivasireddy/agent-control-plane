from enum import StrEnum


class PolicyMode(StrEnum):
    AUTO_APPROVE = "auto_approve"
    REQUIRE_APPROVAL = "require_approval"
    BLOCK = "block"


POLICY_MODE_VALUES: tuple[str, ...] = tuple(mode.value for mode in PolicyMode)

# Safe default: a tool with no policy is never auto-executed.
DEFAULT_POLICY_MODE = PolicyMode.REQUIRE_APPROVAL
DEFAULT_AMOUNT_FIELD = "amount"


def policy_modes_sql_list() -> str:
    return ", ".join(f"'{value}'" for value in POLICY_MODE_VALUES)
