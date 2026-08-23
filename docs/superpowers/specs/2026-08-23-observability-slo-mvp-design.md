# Observability and SLO MVP design

## Purpose

Provide a deployable, Prometheus-compatible observability baseline for the
generic ODA ontology service. The MVP must answer whether the service is
ready, whether tool calls are succeeding within expected latency, and whether
the database-protection controls are actively protecting the service.

The scope is operational safety of the ontology service itself. It is not
analytics for Chinook, NL2SQL, or a particular agent application.

## Scope

### In-process ODA signals

The existing `/metrics` endpoint remains the only metrics export mechanism.
ODA continues to have no Prometheus, Grafana, or OpenTelemetry Collector
runtime dependency.

Metrics use only bounded-cardinality labels. Allowed label values are fixed
tool names, HTTP methods, normalized routes, numeric status codes, error codes, readiness check
names, and documented budget/admission reasons. Tenant IDs, API keys, DSL,
SQL, object IDs, concepts, request IDs, and business values must never become
Prometheus labels.

| Signal | Metric | Labels | Meaning |
|---|---|---|---|
| HTTP calls | `oda_http_requests_total` | `method`, `route`, `status` | Completed HTTP requests, including readiness and metrics endpoints. |
| HTTP latency | `oda_http_request_latency_seconds` | `method`, `route` | End-to-end HTTP duration. |
| Tool calls | `oda_tool_calls_total` | `tool`, `ok` | Existing completed tool-call counter. |
| Tool latency | `oda_tool_latency_seconds` | `tool` | Existing full tool-handler duration. |
| Tool errors | `oda_errors_total` | `tool`, `code` | Failed tool calls by normalized envelope error code. |
| Readiness | `oda_readiness_checks_total` | `check`, `ok` | Result of each T-Box, database, and pgvector readiness check. |
| Readiness latency | `oda_readiness_check_latency_seconds` | `check` | Duration of each individual readiness check. |
| Admission | `oda_rate_limited_total` | `tool`, `reason` | Existing request/concurrency rejection counter. |
| Query data | `oda_query_rows_total` | `tool` | Existing number of returned top-level rows. |
| Query protection | `oda_query_budget_rejections_total` | `budget` | Static query budget rejections. |
| Query protection | `oda_query_truncations_total` | `reason` | Runtime result truncations, normalized to a reason class. |

Counter suffixes and units follow Prometheus conventions. The existing
in-process `Metrics` abstraction renders counters and summary count/sum pairs;
the MVP deliberately does not introduce histogram buckets or client-side
quantiles.

### Logs and traces

HTTP logs remain structured JSON and gain a generated `request_id`. The ID is
returned in the `X-Request-ID` response header, written to HTTP logs, and set
on the HTTP and nested tool spans. It is never a Prometheus label.

Tool spans use the existing `tool:<name>` convention and add only bounded or
non-sensitive attributes: `oda.tool`, `oda.ok`, `oda.error_code`,
`oda.rows`, `oda.truncated`, and `oda.truncation_reasons`. The request span
uses method, route, status, and request id. Query DSL, SQL text, result values,
API keys, and tenant identifiers are excluded.

### External operational assets

- `deploy/prometheus/oda-alerts.yml` provides a small set of alert rules.
- `deploy/grafana/oda-overview.json` is an importable overview dashboard.
- `docs/operations/metrics.md` defines every exported operational metric,
  label values, cardinality rules, and metric ownership.
- `docs/operations/slo.md` defines the service-level objectives and the
  response playbook for alert conditions.

## Data flow

```text
HTTP or MCP tool call
  -> request/tool span + structured log
  -> tool guard emits outcome/latency/error metrics
  -> query/admission/readiness emits specialised metrics
  -> GET /metrics exposes Prometheus text
  -> external Prometheus scrapes ODA
  -> supplied rules/dashboard consume only those metrics
```

MCP lacks an HTTP request boundary, so it receives the common tool metrics and
tool span but not HTTP request metrics or an HTTP request id.

## Alerting

Rules use a `for` duration and conservative thresholds so isolated bad agent
inputs do not page operators:

- `OdaReadinessFailed`: readiness check errors for five minutes.
- `OdaToolServerErrorRateHigh`: `db_error`, `internal_error`, `timeout`, or
  `schema_drift` account for more than 2% of tool calls for ten minutes.
  `validation_error`, `permission_denied`, and `rate_limited` are excluded.
- `OdaToolLatencyHigh`: query p95 approximation is unavailable with summary
  count/sum only, so the MVP alerts on sustained mean query latency above two
  seconds. The SLO makes this limitation explicit.
- `OdaSchemaDriftDetected`: any schema-drift error in five minutes.
- `OdaAdmissionRejectionsHigh`: admission rejection rate above 5% for ten
  minutes; this is a warning about capacity or agent behavior, not an
  availability incident.

The dashboard presents readiness, traffic/errors, latency averages, tool mix,
query budget/rejection reasons, and admission rejections. It does not claim
percentile latency.

## SLOs

The service availability denominator is all completed tool calls excluding
client-invalid and intentionally rejected requests (`validation_error`,
`permission_denied`, `rate_limited`). Availability is the share of that
denominator that succeeds; target: 99.9% over 30 days.

For latency, the MVP reports and alerts on mean duration because its metrics
implementation has count/sum summaries only. It sets an operational target of
mean `query_ontology` latency below two seconds and mean non-query tool latency
below 500ms over the dashboard window. Percentile SLOs are explicitly deferred
until histogram support is introduced.

An SLO breach creates an investigation obligation; the MVP does not implement
automatic error-budget burn alerts, paging integrations, or service throttling.

## Explicit exclusions

- Deployment or lifecycle management of Prometheus, Grafana, Alertmanager,
  Loki, Jaeger, or an OpenTelemetry Collector.
- Notification integrations such as PagerDuty, Slack, or Feishu.
- High-cardinality tenant, query, concept, object, or request metrics.
- LLM provider token, cost, or agent-reasoning monitoring.
- Exact SQLAlchemy pool utilisation gauges; the MVP observes the externally
  visible request/tool consequences rather than depending on pool internals.
- Automatic error-budget enforcement or incident workflow automation.

## Verification

Unit and transport tests will verify metric names/labels, metric increments for
HTTP/readiness/query budgets, request-id propagation, and that sensitive values
are absent from `/metrics`. Tests will parse the generated Prometheus and
Grafana assets enough to catch malformed YAML/JSON and check that every alert
references a documented exported metric. The complete database-backed suite
remains required.
