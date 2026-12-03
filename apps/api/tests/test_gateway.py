import pytest

from app.gateway.cache import InMemoryCache, NullCache
from app.gateway.pricing import PriceTable
from app.gateway.providers import EchoProvider
from app.gateway.router import Gateway
from app.gateway.types import (
    AllProvidersFailed,
    CompletionRequest,
    InvalidProviderRequest,
    TransientProviderError,
)
from tests.fakes import FakeProvider, completion

PRICES = {"test-model": {"input": 1.0, "output": 2.0}}


def _gateway(
    providers: list[FakeProvider],
    *,
    retries: int = 2,
    prices: dict | None = None,
    cache=None,
) -> Gateway:
    return Gateway(
        providers,
        cache=cache or InMemoryCache(),
        prices=PriceTable(prices if prices is not None else PRICES),
        retries=retries,
        retry_backoff_seconds=0,
        cache_ttl_seconds=60,
    )


async def test_routes_to_the_first_healthy_provider() -> None:
    first = FakeProvider("first", [InvalidProviderRequest("bad request")])
    second = FakeProvider("second", [completion()])
    result = await _gateway([first, second]).complete(
        CompletionRequest(prompt="hi"), cache_scope="tenant-a"
    )

    assert result.provider == "second"
    assert result.attempts == 2
    assert first.calls == 1
    assert second.calls == 1


async def test_transient_error_is_retried_on_the_same_provider() -> None:
    provider = FakeProvider(
        "flaky", [TransientProviderError("timeout"), completion(text="ok")]
    )
    result = await _gateway([provider], retries=1).complete(
        CompletionRequest(prompt="hi"), cache_scope="tenant-a"
    )

    assert result.text == "ok"
    assert result.attempts == 2
    assert provider.calls == 2


async def test_non_transient_error_is_not_retried() -> None:
    provider = FakeProvider("bad", [InvalidProviderRequest("nope")])
    with pytest.raises(AllProvidersFailed) as raised:
        await _gateway([provider], retries=3).complete(
            CompletionRequest(prompt="hi"), cache_scope="tenant-a"
        )

    assert provider.calls == 1
    assert "bad: nope" in str(raised.value)


async def test_all_providers_fail_reports_every_attempt() -> None:
    first = FakeProvider(
        "first",
        [TransientProviderError("one"), TransientProviderError("two")],
    )
    second = FakeProvider("second", [InvalidProviderRequest("three")])
    with pytest.raises(AllProvidersFailed) as raised:
        await _gateway([first, second], retries=1).complete(
            CompletionRequest(prompt="hi"), cache_scope="tenant-a"
        )

    assert raised.value.errors == ("first: one", "first: two", "second: three")


async def test_unexpected_provider_exception_falls_back() -> None:
    broken = FakeProvider("broken", [RuntimeError("adapter bug")])
    healthy = FakeProvider("healthy", [completion()])
    result = await _gateway([broken, healthy]).complete(
        CompletionRequest(prompt="hi"), cache_scope="tenant-a"
    )

    assert result.provider == "healthy"
    assert broken.calls == 1


async def test_cache_hit_skips_the_provider_and_reports_savings() -> None:
    provider = FakeProvider("only", [completion(input_tokens=10, output_tokens=5)])
    gateway = _gateway([provider])
    request = CompletionRequest(prompt="same")

    first = await gateway.complete(request, cache_scope="tenant-a")
    second = await gateway.complete(request, cache_scope="tenant-a")

    assert first.cached is False
    assert first.cost_micros == 20
    assert first.attempts == 1
    assert second.cached is True
    assert second.cost_micros == 0
    assert second.saved_cost_micros == 20
    assert second.attempts == 0
    assert provider.calls == 1


async def test_cache_is_scoped_per_caller() -> None:
    provider = FakeProvider(
        "only", [completion(), completion(), completion()]
    )
    gateway = _gateway([provider])
    request = CompletionRequest(prompt="same")

    await gateway.complete(request, cache_scope="tenant-a")
    await gateway.complete(request, cache_scope="tenant-b")
    hit = await gateway.complete(request, cache_scope="tenant-a")

    assert hit.cached is True
    assert provider.calls == 2


async def test_empty_cache_scope_is_rejected() -> None:
    provider = FakeProvider("only", [completion()])
    with pytest.raises(ValueError, match="cache_scope"):
        await _gateway([provider]).complete(
            CompletionRequest(prompt="hi"), cache_scope=""
        )


async def test_cache_can_be_disabled_per_request() -> None:
    provider = FakeProvider("only", [completion(), completion()])
    gateway = _gateway([provider])
    request = CompletionRequest(prompt="same", cache=False)

    first = await gateway.complete(request, cache_scope="tenant-a")
    second = await gateway.complete(request, cache_scope="tenant-a")

    assert first.cached is False
    assert second.cached is False
    assert provider.calls == 2


async def test_unknown_model_price_is_none_not_zero() -> None:
    provider = FakeProvider("only", [completion(model="unpriced"), completion(model="unpriced")])
    gateway = _gateway([provider], prices={})

    first = await gateway.complete(CompletionRequest(prompt="same"), cache_scope="tenant-a")
    second = await gateway.complete(CompletionRequest(prompt="same"), cache_scope="tenant-a")

    assert first.cost_micros is None
    assert second.cached is True
    assert second.saved_cost_micros == 0


async def test_null_cache_never_serves_a_hit() -> None:
    provider = FakeProvider("only", [completion(), completion()])
    gateway = _gateway([provider], cache=NullCache())
    request = CompletionRequest(prompt="same")

    first = await gateway.complete(request, cache_scope="tenant-a")
    second = await gateway.complete(request, cache_scope="tenant-a")

    assert first.cached is False
    assert second.cached is False
    assert provider.calls == 2


async def test_echo_provider_is_deterministic() -> None:
    provider = EchoProvider()
    response = await provider.complete(CompletionRequest(prompt="hello world"))

    assert response.text == "echo: hello world"
    assert response.model == "local-echo"
    assert response.input_tokens == 2
    assert response.output_tokens == 3


def test_prices_are_usd_per_million_tokens() -> None:
    prices = PriceTable({"m": {"input": 0.5, "output": 1.5}})
    # 1000 input tokens at $0.50/M + 2000 output tokens at $1.50/M = 500 + 3000 micro-USD.
    assert prices.cost_micros("m", 1000, 2000) == 3500


def test_negative_prices_are_rejected() -> None:
    with pytest.raises(ValueError, match="negative"):
        PriceTable({"m": {"input": -1, "output": 1}})
