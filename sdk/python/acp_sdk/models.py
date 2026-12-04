"""Transport-neutral view of an action returned by ``/v1/actions``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# A state a caller can observe as final. ``unknown`` is terminal to the SDK because the
# control plane will not replay it automatically; a human has to reconcile it.
TERMINAL_STATES = frozenset({"succeeded", "failed", "rejected", "blocked", "unknown"})


@dataclass(frozen=True)
class Action:
    """One governed action, as the API returned it."""

    id: str
    tool: str
    state: str
    args_digest: str = ""
    result: dict[str, Any] | None = None
    error: str | None = None
    policy_mode: str | None = None
    policy_reason: str | None = None
    raw: Mapping[str, Any] = field(default_factory=dict, repr=False, compare=False)

    @classmethod
    def from_json(cls, payload: Mapping[str, Any]) -> Action:
        return cls(
            id=str(payload["id"]),
            tool=str(payload["tool"]),
            state=str(payload["state"]),
            args_digest=str(payload.get("args_digest") or ""),
            result=payload.get("result"),
            error=payload.get("error"),
            policy_mode=payload.get("policy_mode"),
            policy_reason=payload.get("policy_reason"),
            raw=payload,
        )

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES
