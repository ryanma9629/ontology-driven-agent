# ODA metrics contract

ODA exposes process-local metrics at `GET /metrics` in Prometheus text format.
Prometheus is expected to scrape that endpoint; ODA does not bundle a metrics
server, storage system, or dashboard runtime.

## Label policy

Metrics may use only bounded labels emitted by the runtime: `tool`, `ok`, HTTP
`method`, normalized HTTP `route`, numeric HTTP `status`, error `code`,
readiness `check`, query `budget`, truncation `reason`, and admission `reason`.
Do not add tenant IDs, API keys, request IDs, Modeled SQL, concepts, Rule names,
object keys, or result values as metric labels. In particular, `dsl` and `rule`
are rejected legacy labels: Modeled SQL has no DSL metric dimension and Rules
are not separately evaluated.
Use the request ID in structured logs and traces to investigate an individual
request instead. The in-process registry rejects the known sensitive or legacy
label names `api_key`, `concept`, `dsl`, `object_id`, `query`, `request_id`,
`rule`, `row_key`, `sql`, `tenant`, `tenant_id`, and `value` as a regression
guard. `value` is the counter/summary method argument, never a label.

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
| `oda_query_budget_rejections_total` | counter | `budget` | Static Modeled SQL rejection before DB execution, such as `max_offset` or `max_rows`. |
| `oda_query_truncations_total` | counter | `reason` | Runtime trimming class such as `row_limit` or `response_bytes`. |
| `oda_recall_cards_total` | counter | `tool` | Recall cards returned to an agent. |
| `oda_recall_exact_total` | counter | `tool` | Exact recall matches returned to an agent. |
The metric normalizes runtime trimming to a bounded reason rather than carrying
Model or Link names. This prevents arbitrary T-Box identifiers from becoming
metric labels in a multi-tenant deployment.

## Derived queries

The registry emits summaries as `_sum` and `_count`; calculate a mean duration
over a window as:

```promql
sum(rate(oda_tool_latency_seconds_sum[10m]))
/ clamp_min(sum(rate(oda_tool_latency_seconds_count[10m])), 0.001)
```

These summaries cannot calculate p95/p99. Percentile latency objectives require
a future histogram implementation and are not implied by this metrics contract.

## Demo trace evaluation telemetry

The Chinook demo evaluator emits a versioned JSON report for offline quality
telemetry. It records aggregate question/tool-call counts, repaired and
unrepaired tool failures, `wound_down` question IDs, per-question failure
modes, and terminal quality risks for selected objective questions. Report
format v2 additionally records monotonic wall time, per-call LLM and tool
durations, and only provider-reported OpenAI-compatible token usage. Missing
provider usage is explicit; the evaluator never treats its trace-only token
estimate as billable usage. A repair is credited only when a later successful
call has the matching normalized request; changes to SQL, parameters, or mode
are a new path, not evidence that the original call was repaired. This is
evaluation metadata, not a Prometheus metric: it must not be turned into
unbounded runtime labels or used as an automated factual-answer judge.
