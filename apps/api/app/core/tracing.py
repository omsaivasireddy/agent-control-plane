"""OpenTelemetry tracing, opt-in.

Tracing stays off unless ``ACP_OTEL_ENABLED=true``, so the default deployment and the test suite
carry no exporter, no background thread and no network call. When it is on, the API and the
worker share one setup: a tracer provider, an OTLP/HTTP span exporter and auto-instrumentation
for FastAPI, SQLAlchemy and httpx, so a request, its SQL and its outbound model call appear in a
single trace.

Everything is imported lazily inside the functions, so a deployment that leaves tracing off does
not pay for the OpenTelemetry import either.
"""

import logging
from typing import Any

from app.core.config import settings

logger = logging.getLogger("acp.tracing")

_configured = False
_app_instrumented = False


def tracing_enabled() -> bool:
    return settings.otel_enabled


def init_tracing(
    app: Any = None,
    engine: Any = None,
    service_name: str | None = None,
) -> None:
    """Install the tracer provider and instrumentation once. A no-op when tracing is off."""
    if not settings.otel_enabled:
        return

    global _configured, _app_instrumented
    if not _configured:
        _configure_provider(service_name or settings.otel_service_name)
        _instrument_libraries(engine)
        _configured = True
    if app is not None and not _app_instrumented:
        _instrument_app(app)
        _app_instrumented = True


def shutdown_tracing() -> None:
    """Flush and stop the span exporter. Safe to call when tracing was never enabled."""
    if not _configured:
        return
    from opentelemetry import trace

    provider = trace.get_tracer_provider()
    shutdown = getattr(provider, "shutdown", None)
    if callable(shutdown):
        shutdown()


def _configure_provider(service_name: str) -> None:
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio

    resource = Resource.create({"service.name": service_name})
    provider = TracerProvider(
        resource=resource,
        sampler=ParentBasedTraceIdRatio(settings.otel_trace_sample_ratio),
    )
    if settings.otel_exporter_otlp_endpoint:
        exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint)
    else:
        exporter = OTLPSpanExporter()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    logger.info(
        "tracing enabled: service=%s endpoint=%s",
        service_name,
        settings.otel_exporter_otlp_endpoint or "default",
    )


def _instrument_libraries(engine: Any) -> None:
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

    HTTPXClientInstrumentor().instrument()
    if engine is not None:
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)


def _instrument_app(app: Any) -> None:
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app)
