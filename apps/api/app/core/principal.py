import uuid
from dataclasses import dataclass

from app.core.roles import Role


@dataclass(frozen=True, slots=True)
class Principal:
    """The authenticated caller. Tenant identity always comes from here."""

    tenant_id: uuid.UUID
    role: Role
    auth_method: str
    label: str
    api_key_id: uuid.UUID | None = None
