from enum import StrEnum


class Role(StrEnum):
    AGENT = "agent"
    APPROVER = "approver"
    ADMIN = "admin"
    VIEWER = "viewer"


ROLE_VALUES: tuple[str, ...] = tuple(role.value for role in Role)


def roles_sql_list() -> str:
    return ", ".join(f"'{value}'" for value in ROLE_VALUES)
