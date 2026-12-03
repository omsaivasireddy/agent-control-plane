import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.roles import Role


class SubmitActionRequest(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    args: dict[str, Any] = Field(default_factory=dict)
    run_id: uuid.UUID | None = None


class DecisionRequest(BaseModel):
    args_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    note: str | None = Field(default=None, max_length=2000)


class ActionSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    run_id: uuid.UUID | None
    tool: str
    args_digest: str
    state: str
    policy_mode: str | None
    policy_reason: str | None
    error: str | None
    created_at: datetime
    updated_at: datetime


class ActionDetail(ActionSummary):
    args: dict[str, Any]
    result: dict[str, Any] | None


class ActionList(BaseModel):
    items: list[ActionSummary]
    next_cursor: str | None


class RunStepIn(BaseModel):
    tool: str = Field(min_length=1, max_length=200)
    args: dict[str, Any] = Field(default_factory=dict)


class BudgetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    scope: str
    limit_micros: int | None
    limit_actions: int | None
    spent_micros: int
    spent_actions: int
    remaining_micros: int | None
    remaining_actions: int | None


class SetBudgetRequest(BaseModel):
    limit_micros: int | None = Field(default=None, ge=0)
    limit_actions: int | None = Field(default=None, ge=0)


class RunBudgetIn(BaseModel):
    limit_micros: int | None = Field(default=None, ge=0)
    limit_actions: int | None = Field(default=None, ge=0)


class CreateRunRequest(BaseModel):
    steps: list[RunStepIn] = Field(min_length=1, max_length=50)
    budget: RunBudgetIn | None = None


class ReplayStepOverride(BaseModel):
    index: int = Field(ge=0)
    args: dict[str, Any] = Field(default_factory=dict)


class ReplayRunRequest(BaseModel):
    overrides: list[ReplayStepOverride] = Field(default_factory=list)
    budget: RunBudgetIn | None = None


class RunStepOut(BaseModel):
    index: int
    tool: str
    args_digest: str
    state: str | None
    action_id: uuid.UUID | None


class RunSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: str
    next_step: int
    total_steps: int
    source_run_id: uuid.UUID | None = None
    error: str | None
    created_at: datetime
    updated_at: datetime


class RunDetail(RunSummary):
    steps: list[RunStepOut]
    budget: BudgetOut | None = None


class RunList(BaseModel):
    items: list[RunSummary]
    next_cursor: str | None


class UsageSummary(BaseModel):
    calls: int
    cached_calls: int
    cache_hit_rate: float
    input_tokens: int
    output_tokens: int
    cost_micros: int
    unpriced_calls: int
    saved_cost_micros: int


class PrincipalOut(BaseModel):
    tenant_id: uuid.UUID
    api_key_id: uuid.UUID | None
    role: Role
    auth_method: str


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    role: Role


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    role: str
    created_at: datetime
    revoked_at: datetime | None


class CreatedApiKeyOut(ApiKeyOut):
    api_key: str
