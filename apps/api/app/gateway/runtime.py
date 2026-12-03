"""Process-wide gateway construction and test overrides."""

from app.core.config import ProviderConfig, Settings
from app.core.config import settings as app_settings
from app.gateway.cache import NullCache, RedisCache
from app.gateway.pricing import PriceTable
from app.gateway.providers import EchoProvider, OpenAICompatibleProvider, Provider
from app.gateway.router import Gateway
from app.gateway.types import NoProvidersConfigured

_gateway: Gateway | None = None


def _build_provider(config: ProviderConfig) -> Provider:
    if config.kind == "echo":
        return EchoProvider(
            name=config.name, model=config.model or "local-echo"
        )
    if config.kind == "openai":
        if not config.base_url:
            raise ValueError(f"provider {config.name!r} needs a base_url")
        return OpenAICompatibleProvider(
            name=config.name,
            base_url=config.base_url,
            api_key=config.api_key,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
        )
    raise ValueError(f"unknown gateway provider kind {config.kind!r}")  # pragma: no cover


def build_gateway(settings: Settings | None = None) -> Gateway:
    settings = settings or app_settings
    providers = [_build_provider(config) for config in settings.gateway_providers]
    if not providers:
        raise NoProvidersConfigured("at least one gateway provider is required")

    if settings.gateway_cache_enabled:
        # Imported lazily so a deployment that disables the cache does not need Redis.
        import redis.asyncio as redis

        client = redis.from_url(
            settings.redis_url, encoding="utf-8", decode_responses=True
        )
        cache = RedisCache(client)
    else:
        cache = NullCache()

    return Gateway(
        providers,
        cache=cache,
        prices=PriceTable(settings.gateway_prices),
        retries=settings.gateway_retries,
        retry_backoff_seconds=settings.gateway_retry_backoff_seconds,
        cache_ttl_seconds=settings.gateway_cache_ttl_seconds,
    )


def get_gateway() -> Gateway:
    global _gateway
    if _gateway is None:
        _gateway = build_gateway()
    return _gateway


def configure_gateway(gateway: Gateway) -> None:
    """Test/embedding hook: use a pre-built gateway instead of the settings one."""
    global _gateway
    _gateway = gateway


def reset_gateway() -> None:
    global _gateway
    _gateway = None


async def close_gateway() -> None:
    global _gateway
    if _gateway is not None:
        await _gateway.aclose()
        _gateway = None
