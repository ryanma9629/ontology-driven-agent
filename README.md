# Ontoda

Ontology-driven agent service. Spec and decisions live in [`docs/SPEC.md`](docs/SPEC.md) and [`docs/adr/`](docs/adr/); the domain glossary is in [`CONTEXT.md`](CONTEXT.md).

## Status

- `docs/SPEC.md` — product spec (accepted; §0 tracks implementation status and deviations)
- `ontoda validate` — T-Box YAML loader/validator (SPEC §4)
- `ontoda.query` — query DSL + SQL rewrite engine (SPEC §6), no DB needed
- `ontoda.query.executor` — executes compiled queries against PostgreSQL, with pagination and T-Box-named result shaping (§6-§9)
- `ontoda.recall` — hybrid (exact + semantic) T-Box recall backed by pgvector (§7, §11)
- `ontoda serve` — REST API: the five tools + API-key auth + `GET /metrics` (Prometheus) + structured request logs
- `ontoda mcp` — MCP server (stdio / streamable-http) with the same five tools
- `ontoda drift-check` — mapping vs `information_schema` (schema drift, ADR-0005)
- `ontoda approvals` — write-action approval workflow (ADR-0006)
- `ontoda index` / `ontoda snapshots` — snapshot lifecycle (SPEC §11)
- `ontoda eval-recall` — golden-set recall evaluation, precision@k/recall@k with CI gates (SPEC §13)
- `ontoda demo` — reference pull-based agent over any OpenAI-compatible chat endpoint (default: Aliyun MaaS, `ONTODA_CHAT_MODEL`)
- `ontoda feedback report` — thumbs-down feedback → candidate alias suggestions; repeatedly-failed agent questions → suggest adding a read action/view (SPEC §13)
- OpenTelemetry traces: set `ONTODA_OTEL_ENDPOINT` (OTLP/HTTP) to export tool/service/HTTP spans
- Multi-tenancy: `ONTODA_TENANTS=tenants.yaml` (per-tenant tbox/DSN/API key/write policy)
- Test dataset: Chinook loaded into a local PostgreSQL (below)

## CLI reference

```text
ontoda validate [PATH] [--json]                # validate a T-Box
ontoda serve  [--tbox] [--dsn] [--api-key]     # REST API (set ONTODA_TENANTS for multi-tenant)
ontoda mcp    [--tbox] [--dsn] [--transport]   # MCP server (stdio | streamable-http)
ontoda drift-check [--tbox] [--dsn] [--json]   # schema-drift report
ontoda approvals list|approve|deny [--dsn]     # write-action approvals
ontoda index  [--tbox] [--dsn]                 # build the recall index for a snapshot
ontoda snapshots list|gc [--dsn] [--older-than-days]
ontoda eval-recall --tbox --dsn --golden golden.yaml [--k 3] [--min-recall 0.8]
ontoda feedback report [--dsn] [--min-downvotes]
ontoda demo [--tbox] [--dsn] [--question "..."] [--chat-model ...] [-v|-vv|-vvv]   # reference agent
```

## Embedding configuration

The recall embedder is pluggable (SPEC §11). Default: an OpenAI-compatible
HTTP embedder (`qwen3.7-text-embedding` on Aliyun MaaS). Configure via env
or a gitignored `.env` (see [`.env.example`](.env.example)):

| Variable | Default |
|---|---|
| `ONTODA_EMBEDDING_PROVIDER` | `openai` (or `hash` for the deterministic local embedder) |
| `ONTODA_EMBEDDING_MODEL` | `qwen3.7-text-embedding` |
| `ONTODA_EMBEDDING_BASE_URL` | Aliyun MaaS compatible-mode `/v1` |
| `ONTODA_EMBEDDING_API_KEY` | — (required; never commit) |

The vector dimension is probed automatically; switching embedders drops
and rebuilds the pgvector index table.

## Test environment

A dedicated PostgreSQL container holds the Chinook sample database (11 tables, ~16k rows) for executor/integration tests.

| Item | Value |
|---|---|
| Container | `ontoda-pg` (image `pgvector/pgvector:pg18`, volume `ontoda_pg_data`) |
| Host port | `127.0.0.1:55433` |
| Connection | `postgresql://postgres:ontoda@127.0.0.1:55433/chinook` |
| Data source | https://github.com/lerocha/chinook-database (`Chinook_PostgreSql.sql`) |

Reset the database:

```bash
docker exec -i ontoda-pg psql -U postgres -v ON_ERROR_STOP=1 < Chinook_PostgreSql.sql
```

The Chinook schema is deliberately snake_case with FK columns on the many side (`invoice_line.invoice_id → invoice`, `customer.support_rep_id → employee`), which exercises the projection mapping forms in SPEC §5. `examples/chinook.yaml` covers the whole schema: all 11 tables (incl. the `playlist_track` join), all 43 scalar columns, every foreign key (incl. the self-referential `employee.reports_to`), expression properties, aliases, and read/write/idempotent/HTTP actions.
