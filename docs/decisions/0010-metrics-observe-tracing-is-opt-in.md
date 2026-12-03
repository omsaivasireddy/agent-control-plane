# ADR 0010: Metrics observe, tracing is opt-in

## Status
Accepted

## Context
The control plane makes decisions that matter — whether an action runs, whether it is billed,
whether it is blocked — so we need to see what it is doing: request rates and latencies, how many
submissions are new versus duplicated, which policy modes are being applied, which tools run and
how they fail, what the gateway spends, and how often a budget blocks an action. We also want to
follow one request across the layers it touches: the HTTP handler, the SQL it issues and the
model call it makes.

Three mistakes are easy to make here and hard to undo later:

1. **Letting telemetry become a source of truth.** If any decision (execute, approve, bill)
   reads a counter, the system's correctness now depends on an observability component. Metrics
   are best-effort and lossy; Postgres is the source of truth.
2. **Unbounded labels.** Labelling every series with `tenant_id`, or with the raw request path,
   multiplies the series count without bound. A scrape then costs more than the traffic it
   measures, and the tenant dimension duplicates data the database already holds.
3. **An exporter on the critical path of every deployment.** Forcing a tracer provider, a batch
   processor and a network connection into a default deployment (and the test suite) makes
   "observability is off" impossible and couples startup to a collector that may not exist.

## Decision
**Metrics are in-process Prometheus metrics, always registered, served read-only, and never read
back for a decision.**

- The registry is a private `CollectorRegistry` in `app/core/metrics.py`. The API serves it at
  `GET /metrics`. The worker has no web framework, so it runs a small background HTTP server on
  its own port (`ACP_WORKER_METRICS_PORT`, default `9101`) exposing the same registry, and
  Prometheus scrapes it like the API.
- **Metrics observe; they never gate.** No code path reads a counter to decide anything. Frozen
  decisions stay on the row (policy mode, budget counters); per-tenant numbers are read from
  `/v1/usage` and `/v1/budget`, not from metrics.
- **Labels are low-cardinality and never include `tenant_id`.** HTTP metrics use the matched
  route template (`/v1/actions/{action_id}`), not the raw path, so path parameters do not become
  their own series. Everything else is a bounded enumeration: state, policy mode, submit result,
  tool outcome, budget scope.

**Tracing is opt-in and off by default.**

- When `ACP_OTEL_ENABLED` is false (the default), tracing is inert: the OpenTelemetry packages
  are not even imported, so a default deployment and the test suite pay no exporter, no
  background thread and no network call.
- When it is on, the API and the worker share one setup: a tracer provider, an OTLP/HTTP span
  exporter and auto-instrumentation for FastAPI, SQLAlchemy and httpx, so a request, its SQL and
  its outbound model call appear in a single trace. Sampling is a parent-based trace-id ratio
  (`ACP_OTEL_TRACE_SAMPLE_RATIO`).

The stack ships with the code: Prometheus and a provisioned Grafana dashboard run in
`docker-compose.yml`, and the whole surface is covered by `tests/test_observability.py`.

## Consequences
- Correctness never depends on telemetry. Losing Prometheus, Grafana or the collector changes
  nothing about whether an action runs; losing Postgres does.
- The API and the worker expose the same registry, so one Grafana dashboard serves both.
- Series count grows with the number of code paths (states, modes, tools, providers), not with
  the number of tenants.
- Counters are cumulative and process-global, so tests assert deltas against the real registry
  instead of resetting it. Resetting would hide a metric that forgot its `registry=` and silently
  registered on the default, where two libraries can collide without anyone noticing.
- Adding a new state, mode or provider means adding a label value, not a new pipeline. Adding a
  per-tenant metric is deliberately not possible without an ADR.
- A default deployment starts with one fewer moving part: tracing adds an exporter and a flush
  thread only when asked.
