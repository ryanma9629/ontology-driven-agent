# ODA SLO and alert response

## Scope

These objectives cover the ODA ontology service: its REST/MCP tool boundary,
T-Box lookup, and protected A-Box query path. They do not measure a particular
business ontology, a Chinook result, or an agent model's reasoning quality.

## Service-level objectives

### Availability

Target: **99.9% over 30 days**.

The denominator is completed tool calls excluding client-invalid and
intentionally rejected requests: `validation_error`, `permission_denied`, and
`rate_limited`. The numerator is successful tool calls in that denominator.
`db_error`, `internal_error`, `timeout`, and `schema_drift` consume the error
budget. Empty data results do not count as service failures.

`rule_evaluation_incomplete` is a safe, explicit refusal to claim a result after
an experimental Rule execution bound is reached. Track it with the Rule
evaluation metrics [experimental] and investigate the configured bound or query
shape; do not classify it as an empty match result.

### Latency

Target: mean `query_abox` duration below two seconds and mean non-query
tool duration below 500ms over the dashboard window.

ODA exports summary count/sum pairs rather than histogram buckets in this MVP.
Therefore these are mean-duration objectives, not p95/p99 SLOs. Percentile
objectives are deferred until histogram support is introduced.

## Alert response playbook

| Alert | First investigation action | Escalation condition |
|---|---|---|
| `OdaReadinessFailed` | Request `/ready`; identify whether T-Box, database, or pgvector is failing. | The check remains failed after restoring the dependency. |
| `OdaToolServerErrorRateHigh` | Break down `oda_errors_total` by `tool` and `code`; follow the request ID into traces/logs. | Server-side errors stay above 2% for the alert window. |
| `OdaToolLatencyHigh` | Inspect mean query duration, database health, and query protection metrics. | Mean query latency remains above two seconds after reducing load or fixing DB health. |
| `OdaSchemaDriftDetected` | Run `oda drift-check` and compare the mapped T-Box source with the database schema. | A compatible mapping cannot be restored promptly. |
| `OdaAdmissionRejectionsHigh` | Inspect traffic, agent parallelism, and rate/concurrency configuration. | Rejections persist after expected load is restored or limits are intentionally changed. |

The MVP creates an investigation obligation only. It does not implement paging,
notification integrations, automatic error-budget burn alerts, or automatic
throttling.

## Assets

- Prometheus rules: [`deploy/prometheus/oda-alerts.yml`](../../deploy/prometheus/oda-alerts.yml)
- Grafana dashboard: [`deploy/grafana/oda-overview.json`](../../deploy/grafana/oda-overview.json)
- Metric dictionary: [`docs/operations/metrics.md`](metrics.md)
