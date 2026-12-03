import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_worker_lease_must_outlive_the_tool_timeout() -> None:
    with pytest.raises(ValidationError):
        Settings(worker_lease_seconds=10, tool_timeout_seconds=30)


def test_worker_lease_equal_to_the_timeout_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(worker_lease_seconds=30, tool_timeout_seconds=30)


def test_default_worker_lease_is_valid() -> None:
    settings = Settings()
    assert settings.worker_lease_seconds > settings.tool_timeout_seconds
