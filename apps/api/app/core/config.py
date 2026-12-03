from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
