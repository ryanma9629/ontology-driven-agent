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

REST exposes the same 8 ontology tools at `POST /tools/<tool-name>`.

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
