"""Import every model here so Alembic autogenerate sees the full metadata."""

from app.models.action import Action
from app.models.action_event import ActionEvent
from app.models.api_key import ApiKey
from app.models.approval import Approval
from app.models.budget import Budget
from app.models.gateway_call import GatewayCall
from app.models.policy import Policy
from app.models.run import Run
from app.models.run_event import RunEvent
from app.models.tenant import Tenant

__all__ = [
    "Action",
    "ActionEvent",
    "ApiKey",
    "Approval",
    "Budget",
    "GatewayCall",
    "Policy",
    "Run",
    "RunEvent",
    "Tenant",
]
