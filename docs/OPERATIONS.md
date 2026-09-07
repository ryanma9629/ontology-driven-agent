# Oda operations

This guide covers how to run Oda as a service backend and how to operate the
basic production-facing controls.

## Serve REST

```bash
uv run oda serve \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --api-key dev
```

REST exposes the same 9 ontology tools at `POST /tools/<tool-name>`.

Useful endpoints:

| Endpoint | Purpose |
|---|---|
| `GET /health` | process liveness |
| `GET /ready` | T-Box, database, and pgvector readiness |
| `GET /metrics` | Prometheus-compatible metrics |

## Serve MCP

Local stdio MCP server:

```bash
uv run oda mcp --tbox <tbox.yaml> --abox <postgres-dsn>
```

Streamable HTTP MCP server:

```bash
uv run oda mcp \
  --tbox <tbox.yaml> \
  --abox <postgres-dsn> \
  --transport streamable-http \
  --host 127.0.0.1 \
  --port 8001
```

Generate MCP client configuration:

```bash
uv run oda mcp --print-config --tbox <tbox.yaml> --abox <postgres-dsn>
```

Run the MCP integration smoke test:

```bash
uv run oda mcp smoke-test --tbox <tbox.yaml> --abox <postgres-dsn>
```

The smoke test prints the client JSON, checks service readiness, lists the MCP
tools, and runs one `find_ontology_entities` call.

Oda remains stateless across MCP/REST calls. An external Agent owns conversation
history and may load the optional repository [Agent Skills](../skills/) to
apply the tool contract consistently across discovery, analysis, and follow-up
questions.

## Query validation, diagnostics, and evidence

`query_abox` defaults to `mode="execute"`. Optional `mode="validate"`
runs the same parse, semantic validation, and physical compilation, without
connecting to the database. A successful validation returns `valid=true`,
`validation_scope="static"`, `schema_ver`, ordered `columns` (name and
semantic type), and `effective_limit`. It returns no rows or physical SQL.
Validation cannot prove that physical mappings are current, runtime
expressions will succeed, or a query answers the user's intended question.

For example, after discovering Customer:

```json
{
  "sql": "SELECT c.customer_id AS id FROM Customer AS c LIMIT 10",
  "mode": "validate"
}
```

Both modes accept optional `expected_schema_ver`, taken from the top-level
`data.schema_ver` of `find_ontology_entities` or `get_ontology_entity`.
Model and Rule inspection both expose this version. A mismatch returns
`schema_version_mismatch` before compilation or database access. Re-read
the ontology before continuing. A T-Box version identifies semantic mappings;
it is not a database snapshot, data freshness guarantee, or resumable session.

Execution retains `items`, `truncated`, optional `digest` and attribution
references. New `metadata` contains `schema_ver`, ordered `columns`,
`effective_limit`, `truncation_reasons` (`row_limit` / `response_bytes`),
and `reference_level` (`none`, `query`, or `row`). Empty results retain
column types. Types describe semantic values, not wire encoding; Decimal
values can be serialized as strings by the transports. The reference level describes attribution granularity, not
answer confidence. The byte budget bounds executor rows/keys, not the entire
serialized transport envelope including digest, references, and metadata.

REST and MCP publish the same query response schema; MCP also provides
structured query output. All nine MCP tool descriptions come from the same
registry as the reference Agent's descriptions.

Known repair classes include stateless `error.repair` requirements:
`class`, `next_step`, and `max_equivalent_retries`. The client must
enforce the retry policy; Oda does not track conversational attempts.
`schema_mapping_required` permits no equivalent retry. Other classified
authoring failures allow at most one equivalent retry before changing paths,
re-reading the ontology, or answering from existing evidence. An unknown
repair class carries no invented policy. Static validation success never
clears a known execution failure circuit in the reference Agent.

## Deterministic verification and trace reports

CI runs on pushes, pull requests, and manual dispatch. PostgreSQL and pgvector
are required; database tests must not silently skip. The core suite excludes
`test_zyb_marketing_tbox.py` and `test_zyb_mysql_import.py` because their
private/local example assets are not tracked. Run those separately when the
ZYB fixtures are available. No live paid model call is required by CI.

The Chinook trace helper is not an answer-correctness judge.
`later_tool_success` means a subsequent invocation of the same tool succeeded;
it does not establish that an earlier failure was repaired. `repaired=true`
requires a matching normalized request, including parameters and query mode.
Only presentation flags (`digest`, `include_refs`) are ignored. A changed
query may be a useful recovery, but its relationship to the original failure
remains unverified.

## Readiness

`GET /ready` checks:

- T-Box loading and validation.
- Database checkout.
- pgvector extension availability.

It returns HTTP 503 until all configured tenants are ready. Readiness validates
the service boundary only; it does not query business data or evaluate Rules.

## Operate semantic Rules [experimental]

Rules are T-Box business definitions, not an executable rule engine. Agents
discover them with `find_ontology_entities`, inspect them with
`get_ontology_entity`, and use their definitions when writing ordinary Modeled
SQL A-Box queries. Rule retrieval has no independent database execution, pagination,
runtime budget, or Rule-specific metrics.

## Metrics and alerts

Oda exposes Prometheus text format at `GET /metrics`.

Included deployment assets:

- Metric dictionary: [docs/operations/metrics.md](operations/metrics.md)
- SLO and alert response guide: [docs/operations/slo.md](operations/slo.md)
- Prometheus rules: [deploy/prometheus/oda-alerts.yml](../deploy/prometheus/oda-alerts.yml)
- Grafana dashboard: [deploy/grafana/oda-overview.json](../deploy/grafana/oda-overview.json)

Oda does not bundle Prometheus, Grafana, or notification integrations.

## Build or refresh the recall index

Use this after changing the T-Box or embedding configuration:

```bash
uv run oda index --tbox <tbox.yaml> --abox <postgres-dsn>
```

## Manage snapshots

List indexed T-Box snapshots:

```bash
uv run oda snapshots list --abox <postgres-dsn>
```

Prune old snapshots:

```bash
uv run oda snapshots gc --abox <postgres-dsn> --older-than-days 30
```

Snapshots identify T-Box content versions used by the semantic recall index.

## Check schema drift

Run before deployment or after source database migrations:

```bash
uv run oda drift-check --tbox <tbox.yaml> --abox <postgres-dsn>
```

`drift-check` compares T-Box mappings with the physical PostgreSQL schema.
Query-time drift is returned to tools as `schema_drift`.

## Validate T-Boxes

Basic validation:

```bash
uv run oda validate <tbox.yaml>
```

Production contract validation:

```bash
uv run oda validate <tbox.yaml> --strict
```

`--strict` is deterministic. It checks service-contract readiness; it does not
judge whether the ontology is a good business model. Use
[docs/AUTHORING_TBOX.md](AUTHORING_TBOX.md) for authoring guidance.

## Lint T-Box quality

Run deterministic ontology-quality warnings:

```bash
uv run oda tbox-lint <tbox.yaml>
```

Machine-readable output:

```bash
uv run oda tbox-lint <tbox.yaml> --json
```

Optional CI gate:

```bash
uv run oda tbox-lint <tbox.yaml> --fail-on warning
```

`tbox-lint` does not call an LLM. It flags likely authoring risks such as
missing aliases, very short descriptions, isolated object types, technical
properties, physical-key link names, missing inverse links, raw condition
links, and non-idempotent write actions.

## Approvals

Migrate Action metadata explicitly before enabling Actions. Preview may persist
preparation metadata; status never migrates, renews, reconciles, or calls a
provider. All modes require grants; writes additionally require trusted review
or named preauthorization.

```bash
uv run oda actions migrate --abox <postgres-dsn>
uv run oda actions storage-status --abox <postgres-dsn>
uv run oda approvals list --tenant <tenant> --status pending_approval --abox <postgres-dsn>
uv run oda approvals approve <invocation-uuid> --tenant <tenant> --tbox <current-tbox.yaml> --abox <postgres-dsn>
uv run oda approvals deny <invocation-uuid> --tenant <tenant> --tbox <current-tbox.yaml> --abox <postgres-dsn>
```

CLI review trusts the local operator's database access and records the OS user.
There is no `--actor` option. Numeric legacy approval IDs cannot authorize new
invocations. Legacy Action tables are retained as unmanaged historical data;
`oda actions migrate` neither converts nor drops them. Review checks the current T-Box against the frozen invocation.
Approval changes `pending_approval` to `ready`, without executing business SQL;
the owner must explicitly call `invoke_action(mode="execute", invocation_id=...)`.

REST administration uses a separate configured reviewer credential:

- `GET /admin/actions/invocations?status=pending_approval&limit=100`
- `GET /admin/actions/invocations/{invocation_id}`
- `POST /admin/actions/invocations/{invocation_id}/decision`, with only
  `{"decision":"approve"}` or `{"decision":"deny"}` in the body.

These are not Agent tools. Worker credentials cannot review; reviewer
credentials do not gain execution grants. Public status is tenant- and
owner-scoped. `ok=true` means the request was handled, not that a mutation
succeeded: inspect `data.status`, `effect_state`, and `next_step`. On an
uncertain outcome, retain the same invocation ID and never automatically
redispatch a mutation. SQL recovery exists internally. HTTP reconciliation is
an explicit trusted operations pass, never a public Agent tool:

```bash
uv run oda actions reconcile \
  --tenant <tenant> \
  --tbox <current-tbox.yaml> \
  --abox <postgres-dsn> \
  --once
```

Use `--watch --interval 30` only when an operator intentionally wants repeated
bounded passes. The command loads only deployment-installed HTTP adapters,
reconciles due accepted invocations, and never resends their original request.
It authenticates as the local OS operator; it has no `--actor` override. A
service host may instead call `OdaService.reconcile_http_actions` with a
principal explicitly listed in `actions.reconcilers`.

## Evaluate recall

Evaluate recall quality against a golden query set:

```bash
uv run oda eval-recall \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --golden examples/chinook/recall_golden.yaml
```

Optional CI gates:

```bash
uv run oda eval-recall \
  --tbox <tbox.yaml> \
  --abox <postgres-dsn> \
  --golden <golden.yaml> \
  --min-precision 0.8 \
  --min-recall 0.8
```
