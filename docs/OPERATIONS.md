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

REST exposes the same 10 ontology tools at `POST /tools/<tool-name>`, including
`evaluate_rule` for executable T-Box Rules [experimental].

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

## Readiness

`GET /ready` checks:

- T-Box loading and validation.
- Database checkout.
- pgvector extension availability.

It returns HTTP 503 until all configured tenants are ready. The response also
contains a `rules` summary [experimental]: total Rules, semantic-only Rules, declared
executable Rules, backend-available Rules, backend-unavailable Rules, and a
status. A backend-unavailable executable Rule makes readiness `degraded` and
therefore not ready, even when the T-Box, database, and pgvector checks pass.
This readiness check compiles declarations only; it does not query business
data.

## Operate Rule evaluation [experimental]

Use `evaluate_rule` only after calling `get_ontology_entity` for a Rule and confirming that it has an
implementation. Semantic-only Rules return `rule_not_executable`. Validate Rule
inputs before retrying errors: the public error surface also includes
`unknown_rule`, `rule_input_missing`, `rule_input_invalid`,
`rule_dependency_cycle`, `rule_backend_unsupported`, `rule_scope_invalid`, and
`rule_evaluation_incomplete`.

An unscoped evaluation returns positive matches in deterministic pagination.
Pass its opaque `next_cursor` back as `cursor`; do not construct or reuse a
cursor with a different Rule, inputs, or T-Box snapshot. Scoped evaluation
returns one three-state decision for each requested subject and does not accept
a cursor. `not_matched` is returned only when an `assessed_step` proves that the
subject was assessable; otherwise absence is `indeterminate`.

`rule_evaluation_incomplete` means a timeout, dependency-depth, step,
subject-count, intermediate-row, or backend-completeness bound prevented a safe
answer. Reduce scope, tune the documented `rules.*` budget deliberately, or
investigate the backing service; never treat it as an empty match set.

Rule traces are emitted as `rule_evaluation_started`, `rule_plan_compiled`,
`rule_step_started`, `rule_step_finished`, and `rule_evaluation_finished`.
They carry the Rule name, step metadata, status, count, and duration for
structured trace/log investigation. Rule names must not be Prometheus labels.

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

Write actions are approval-gated unless explicitly allowed by policy.

```bash
uv run oda approvals list --abox <postgres-dsn>
uv run oda approvals approve <id> --abox <postgres-dsn>
uv run oda approvals deny <id> --abox <postgres-dsn>
```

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
