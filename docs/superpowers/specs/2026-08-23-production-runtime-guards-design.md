# Production runtime guards design

## Goal

Make the existing ontology service safer to operate in production without
adding domain capabilities. The work covers readiness, PostgreSQL connection
pooling, per-tenant in-process admission control, and bounded query results.

## Decisions

- `/health` remains a process liveness endpoint. `/ready` is a dependency
  readiness endpoint and returns HTTP 503 when any configured tenant cannot
  validate its already-loaded T-Box, borrow a database connection, execute a
  cheap query, or confirm the pgvector extension is available.
- Engine construction receives explicit pool settings from `engine` config:
  pool size, overflow, checkout timeout, recycle age, and pre-ping. The
  existing PostgreSQL statement timeout remains separate.
- Request admission is per `OdaService` (therefore per tenant) and is
  in-process only for this iteration. A token bucket limits tool requests,
  while semaphores cap all requests and the query/action subsets. Rejections
  return the normal `rate_limited` error envelope with a retry hint.
- All REST and MCP tools pass through the same service admission boundary.
  Direct SDK calls stay unmetered because they are not transport tool calls.
- Query budgets reject static excesses before database access: offset,
  requested output columns, and traverse-link count. Row count and link depth
  retain their existing capped behavior. Deferred traversal rows and rendered
  response bytes are execution budgets: output is truncated and the response
  declares every truncation reason.
- No distributed quota backend, query-plan cost estimation, schema drift scan,
  recall rebuild, or embedding-provider check is part of readiness.

## Configuration

```yaml
engine:
  statement_timeout_ms: 5000
  pool_size: 5
  max_overflow: 5
  pool_timeout_seconds: 10
  pool_recycle_seconds: 1800
  pool_pre_ping: true

rate_limit:
  enabled: true
  requests_per_minute: 120
  burst: 30
  max_concurrent_requests: 16
  max_concurrent_queries: 4
  max_concurrent_actions: 2

query:
  max_depth: 4
  max_rows: 100
  max_offset: 10000
  max_projection_columns: 30
  max_traverse_links: 4
  max_deferred_traverse_rows: 500
  max_response_bytes: 1048576
```

## Result contract

Existing `truncated` remains true for capped results. A non-empty
`truncation_reasons` list explains whether the top-level row cap, a deferred
traverse cap, or a response-byte cap was applied. The opaque cursor advances
by the number of returned top-level rows when possible.
