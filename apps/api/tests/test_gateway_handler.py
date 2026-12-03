import uuid

import pytest
from pydantic import ValidationError

from app.core.tooling import ToolContext
from app.gateway.cache import InMemoryCache
from app.gateway.handler import llm_complete
from app.gateway.pricing import PriceTable
from app.gateway.router import Gateway
from app.gateway.runtime import configure_gateway, reset_gateway
from tests.fakes import FakeProvider, completion

PRICES = {"test-model": {"input": 1.0, "output": 2.0}}


@pytest.fixture(autouse=True)
def _gateway() -> None:
    reset_gateway()
    yield
    reset_gateway()


def _context(tenant_id: uuid.UUID | None = None) -> ToolContext:
    return ToolContext(
        tenant_id=tenant_id or uuid.uuid4(),
        action_id=uuid.uuid4(),
        run_id=None,
        actor="agent",
    )


def _install(provider: FakeProvider) -> None:
    configure_gateway(
        Gateway(
            [provider],
            cache=InMemoryCache(),
            prices=PriceTable(PRICES),
            retries=1,
            cache_ttl_seconds=60,
        )
    )


async def test_handler_returns_text_and_usage() -> None:
    provider = FakeProvider("test", [completion(text="answer", input_tokens=10, output_tokens=5)])
    _install(provider)

    result = await llm_complete({"prompt": "question"}, _context())

    assert result.payload["text"] == "answer"
    assert result.payload["model"] == "test-model"
    assert result.payload["cached"] is False
    assert result.payload["usage"]["input_tokens"] == 10
    assert result.payload["usage"]["cost_micros"] == 20
    assert result.usage is not None
    assert result.usage.provider == "test"
    assert result.usage.attempts == 1


async def test_handler_cache_hit_reports_saved_cost() -> None:
    provider = FakeProvider("test", [completion(input_tokens=10, output_tokens=5)])
    _install(provider)
    context = _context()

    first = await llm_complete({"prompt": "same"}, context)
    second = await llm_complete({"prompt": "same"}, context)

    assert first.usage is not None and first.usage.cached is False
    assert second.payload["cached"] is True
    assert second.usage is not None
    assert second.usage.cost_micros == 0
    assert second.usage.saved_cost_micros == 20
    assert provider.calls == 1


async def test_handler_cache_is_scoped_by_tenant() -> None:
    provider = FakeProvider("test", [completion(), completion()])
    _install(provider)
    first_tenant = uuid.uuid4()
    second_tenant = uuid.uuid4()

    await llm_complete({"prompt": "same"}, _context(first_tenant))
    await llm_complete({"prompt": "same"}, _context(second_tenant))
    hit = await llm_complete({"prompt": "same"}, _context(first_tenant))

    assert hit.payload["cached"] is True
    assert provider.calls == 2


async def test_handler_rejects_unknown_arguments() -> None:
    _install(FakeProvider("test", [completion()]))

    with pytest.raises(ValidationError):
        await llm_complete({"prompt": "hi", "unexpected": True}, _context())


async def test_handler_rejects_an_empty_prompt() -> None:
    _install(FakeProvider("test", [completion()]))

    with pytest.raises(ValidationError):
        await llm_complete({"prompt": ""}, _context())
