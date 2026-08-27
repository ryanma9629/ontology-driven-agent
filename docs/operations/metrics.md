# ODA metrics contract

ODA exposes process-local metrics at `GET /metrics` in Prometheus text format.
Prometheus is expected to scrape that endpoint; ODA does not bundle a metrics
server, storage system, or dashboard runtime.

## Label policy

Metrics may use only bounded labels: `tool`, `ok`, experimental Rule
evaluation `status` and `step_type`, HTTP `method`, normalized HTTP `route`,
numeric HTTP `status`, `code`, readiness `check`, query `budget`, truncation
`reason`, and admission `reason`. Do not add tenant IDs, API keys, request
IDs, DSL, SQL, concepts, Rule names, object keys, or result values as metric
labels.
Use the request ID in structured logs and traces to investigate an individual
request instead. The in-process registry rejects the known sensitive label
names `tenant`, `tenant_id`, `api_key`, `request_id`, `query`, `dsl`, `sql`,
`concept`, `object_id`, `row_key`, and `value` as a regression guard.

## HTTP and tool signals

| Metric | Type | Labels | Source and meaning |
|---|---|---|---|
| `oda_http_requests_total` | counter | `method`, `route`, `status` | Completed REST requests, including `/health`, `/ready`, and `/metrics`. |
| `oda_http_request_latency_seconds` | summary count/sum | `method`, `route` | End-to-end REST request duration. It is not a percentile histogram. |
| `oda_tool_calls_total` | counter | `tool`, `ok` | Completed REST or MCP tool call. `ok` is `true` only for a successful envelope. |
| `oda_tool_latency_seconds` | summary count/sum | `tool` | Tool-handler duration, including semantic validation and downstream work. |
| `oda_errors_total` | counter | `tool`, `code` | Failed tool calls by normalized ODA envelope error code. |

`X-Request-ID` is generated for every REST response and is present in the
`oda.http` JSON log and associated OpenTelemetry spans. It is intentionally
not an exported metric label.

## Dependency and protection signals

| Metric | Type | Labels | Source and meaning |
|---|---|---|---|
| `oda_readiness_checks_total` | counter | `check`, `ok` | T-Box, database, and pgvector results produced by `/ready`. |
| `oda_readiness_check_latency_seconds` | summary count/sum | `check` | Individual readiness-check duration. |
| `oda_rate_limited_total` | counter | `tool`, `reason` | Per-tenant in-process admission rejections. |
| `oda_query_rows_total` | counter | `tool` | Top-level A-Box rows returned by `query_abox`. |
| `oda_query_budget_rejections_total` | counter | `budget` | Static query rejection before DB execution: `max_offset`, `max_depth`, `max_projection_columns`, or `max_traverse_links`. |
| `oda_query_truncations_total` | counter | `reason` | Runtime trimming class such as `row_limit`, `response_bytes`, or `deferred_traverse_rows`. |
| `oda_recall_cards_total` | counter | `tool` | Recall cards returned to an agent. |
| `oda_recall_exact_total` | counter | `tool` | Exact recall matches returned to an agent. |
| `oda_rule_evaluations_total` | counter | `status` | Completed executable Rule evaluations [experimental]: `success`, `error`, or `incomplete`. |
| `oda_rule_evaluation_duration_seconds` | summary count/sum | `status` | End-to-end deterministic Rule evaluation duration [experimental]. |
| `oda_rule_evaluation_steps_total` | counter | `step_type` | Rule plan steps entered [experimental], with bounded types `query`, `rule`, or `set`. |
| `oda_rule_matches_total` | counter | none | Positive matches returned by successful Rule evaluations [experimental]. |
| `oda_rule_evaluation_incomplete_total` | counter | `reason` | Safe Rule evaluation aborts [experimental], normalized by bound reason such as `timeout`, `intermediate_rows`, or `dependency_depth`. |

Rule names [experimental] and individual subject keys belong in structured
traces/logs, never in Prometheus labels. Use the evaluation fingerprint and
request ID to correlate a Rule execution [experimental] with its trace.

The response field may retain a detailed value such as
`deferred_traverse_rows:lines`, but the metric normalizes it to
`deferred_traverse_rows`. This prevents arbitrary T-Box link names from
becoming metric labels in a multi-tenant deployment.

## Derived queries

The registry emits summaries as `_sum` and `_count`; calculate a mean duration
over a window as:

```promql
sum(rate(oda_tool_latency_seconds_sum[10m]))
/ clamp_min(sum(rate(oda_tool_latency_seconds_count[10m])), 0.001)
```

These summaries cannot calculate p95/p99. Percentile latency objectives require
a future histogram implementation and are not implied by this metrics contract.
