from typing import Literal

from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class ProviderConfig(BaseModel):
    """One gateway provider, in fallback order."""

    name: str = Field(min_length=1, max_length=100)
    kind: Literal["openai", "echo"] = "echo"
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = Field(default=None, max_length=200)
    timeout_seconds: float = Field(default=10.0, gt=0)

    @model_validator(mode="after")
    def _openai_needs_a_base_url(self) -> "ProviderConfig":
        if self.kind == "openai" and not self.base_url:
            raise ValueError("openai providers need base_url")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ACP_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+asyncpg://acp:acp@localhost:5432/acp"
    redis_url: str = "redis://localhost:6379/0"

    # OIDC is enabled only when issuer, audience and JWKS URL are all set.
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_algorithms: str = "RS256"
    oidc_tenant_claim: str = "tenant_id"
    oidc_role_claim: str = "role"
    oidc_leeway_seconds: int = 30

    # Durable execution. The lease must exceed the longest handler timeout, otherwise a slow
    # handler can lose its run to another worker while it is still running.
    worker_lease_seconds: int = 60
    worker_poll_seconds: float = 1.0
    worker_id: str | None = None
    tool_timeout_seconds: float = 30.0

    # LLM gateway. Providers are tried in order; the first is the default. The local echo
    # provider keeps the demo runnable without credentials; point `kind` at "openai" and set
    # base_url/api_key for a real provider.
    gateway_providers: list[ProviderConfig] = Field(
        default_factory=lambda: [
            ProviderConfig(name="local", kind="echo", model="local-echo")
        ]
    )
    gateway_prices: dict[str, dict[str, float]] = Field(default_factory=dict)
    # Extra attempts per provider after the first one. 2 means at most 3 attempts.
    gateway_retries: int = Field(default=2, ge=0, le=5)
    gateway_retry_backoff_seconds: float = Field(default=0.2, ge=0, le=10)
    gateway_cache_enabled: bool = True
    gateway_cache_ttl_seconds: int = Field(default=300, ge=1)

    # Submission rate limiting. Disabled by default; when enabled it uses Redis and fails open.
    rate_limit_enabled: bool = False
    rate_limit_requests: int = Field(default=600, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)

    # Observability. Prometheus metrics are always on (cheap and in-process) and are served at
    # /metrics; the worker serves the same registry on its own port so Prometheus can scrape it.
    # Tracing is opt-in: spans are exported over OTLP only when enabled with an endpoint.
    metrics_enabled: bool = True
    worker_metrics_enabled: bool = True
    worker_metrics_port: int = Field(default=9101, ge=1, le=65535)
    otel_enabled: bool = False
    otel_service_name: str = "acp-api"
    otel_exporter_otlp_endpoint: str | None = None
    otel_trace_sample_ratio: float = Field(default=1.0, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _lease_outlives_handlers(self) -> "Settings":
        if self.tool_timeout_seconds <= 0:
            raise ValueError("ACP_TOOL_TIMEOUT_SECONDS must be positive")
        if self.worker_lease_seconds <= self.tool_timeout_seconds:
            raise ValueError(
                "ACP_WORKER_LEASE_SECONDS must be greater than "
                "ACP_TOOL_TIMEOUT_SECONDS so a live handler keeps its run"
            )
        return self

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer and self.oidc_audience and self.oidc_jwks_url)

    @property
    def oidc_algorithm_list(self) -> list[str]:
        return [part.strip() for part in self.oidc_algorithms.split(",") if part.strip()]


settings = Settings()
