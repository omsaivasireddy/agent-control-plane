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


def test_default_gateway_provider_is_the_offline_echo() -> None:
    settings = Settings()
    assert settings.gateway_providers[0].kind == "echo"
    assert settings.gateway_cache_enabled is True


def test_openai_provider_requires_a_base_url() -> None:
    with pytest.raises(ValidationError):
        Settings(gateway_providers=[{"name": "openai", "kind": "openai"}])


def test_gateway_retries_are_bounded() -> None:
    with pytest.raises(ValidationError):
        Settings(gateway_retries=-1)
    with pytest.raises(ValidationError):
        Settings(gateway_retries=6)
