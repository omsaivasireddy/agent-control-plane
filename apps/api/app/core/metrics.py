"""Prometheus metrics.

Metrics observe; they never gate a decision. Every metric here is cheap, in-process and always
registered, and the registry is served at ``/metrics`` by the API and, on its own port, by the
worker.

Labels are deliberately low-cardinality. ``tenant_id`` is never a label: it would multiply every
series without bound. Per-tenant numbers come from the database (``/v1/usage``), not from
metrics. Route labels use the matched template (``/v1/actions/{action_id}``), never the raw path,
so path parameters do not become their own series.
"""

import logging

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)

logger = logging.getLogger("acp.metrics")

METRICS_PATH = "/metrics"

REGISTRY = CollectorRegistry(auto_describe=True)

# --- HTTP ---
HTTP_REQUESTS = Counter(
    "acp_http_requests_total",
    "HTTP requests handled, by method, route template and status code.",
    ["method", "path", "status"],
    registry=REGISTRY,
)
HTTP_REQUEST_DURATION = Histogram(
    "acp_http_request_duration_seconds",
    "HTTP request duration in seconds, by method and route template.",
    ["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=REGISTRY,
)

# --- Ledger ---
ACTIONS_SUBMITTED = Counter(
    "acp_actions_submitted_total",
    "Action submissions by outcome: a new action, a duplicate replay, or a key conflict.",
    ["result"],
    registry=REGISTRY,
)
ACTION_TRANSITIONS = Counter(
    "acp_action_transitions_total",
    "Action state transitions by destination state.",
    ["to_state"],
    registry=REGISTRY,
)
RUN_TRANSITIONS = Counter(
    "acp_run_transitions_total",
    "Run state transitions by destination state.",
    ["to_state"],
    registry=REGISTRY,
)
POLICY_DECISIONS = Counter(
    "acp_policy_decisions_total",
    "Policy evaluations by the mode that was applied.",
    ["mode"],
    registry=REGISTRY,
)

# --- Execution ---
TOOL_EXECUTIONS = Counter(
    "acp_tool_executions_total",
    "Tool handler invocations by tool and outcome.",
    ["tool", "outcome"],
    registry=REGISTRY,
)
TOOL_DURATION = Histogram(
    "acp_tool_duration_seconds",
    "Tool handler duration in seconds by tool.",
    ["tool"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=REGISTRY,
)

# --- Gateway and budgets ---
GATEWAY_CALLS = Counter(
    "acp_gateway_calls_total",
    "Billed gateway calls by provider, model and whether the response came from cache.",
    ["provider", "model", "cached"],
    registry=REGISTRY,
)
GATEWAY_TOKENS = Counter(
    "acp_gateway_tokens_total",
    "Billed tokens by provider and direction (input or output).",
    ["provider", "direction"],
    registry=REGISTRY,
)
GATEWAY_COST = Counter(
    "acp_gateway_cost_micros_total",
    "Billed cost in micro-USD by provider.",
    ["provider"],
    registry=REGISTRY,
)
BUDGET_BLOCKED = Counter(
    "acp_budget_blocked_total",
    "Actions blocked because a budget was exhausted, by scope (tenant or run).",
    ["scope"],
    registry=REGISTRY,
)


def render() -> bytes:
    """Serialise the registry in the Prometheus text exposition format."""
    return generate_latest(REGISTRY)


__all__ = [
    "ACTIONS_SUBMITTED",
    "ACTION_TRANSITIONS",
    "BUDGET_BLOCKED",
    "CONTENT_TYPE_LATEST",
    "GATEWAY_CALLS",
    "GATEWAY_COST",
    "GATEWAY_TOKENS",
    "HTTP_REQUESTS",
    "HTTP_REQUEST_DURATION",
    "METRICS_PATH",
    "POLICY_DECISIONS",
    "REGISTRY",
    "RUN_TRANSITIONS",
    "TOOL_DURATION",
    "TOOL_EXECUTIONS",
    "render",
    "route_template",
    "serve_metrics",
]


def route_template(scope: dict) -> str:
    """The matched route template for a request scope, or ``<unmatched>``.

    Starlette stores the matched route on the scope; using its template instead of the raw path
    keeps label cardinality bounded because ids and cursors never become their own series.
    """
    route = scope.get("route")
    template = getattr(route, "path", None)
    return template if isinstance(template, str) else "<unmatched>"


def serve_metrics(port: int) -> bool:
    """Start a background HTTP server exposing this registry. Returns whether it started.

    Used by the worker, which has no web framework of its own. The server runs in a daemon
    thread and serves the same registry the API exposes.
    """
    from prometheus_client import start_http_server

    try:
        start_http_server(port, registry=REGISTRY)
    except OSError as exc:
        logger.warning("could not start metrics server on port %s: %s", port, exc)
        return False
    logger.info("serving metrics on :%s%s", port, METRICS_PATH)
    return True
