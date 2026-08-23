# ontology-driven-agent

Ontology-driven agent service. Agent tool reference: [`docs/TOOLS.md`](docs/TOOLS.md) (11 tools, inputs/outputs/examples). Capabilities & implementation path: [`docs/CAPABILITIES.md`](docs/CAPABILITIES.md) ([中文版](docs/CAPABILITIES.zh-CN.md)). Spec and decisions live in [`docs/SPEC.md`](docs/SPEC.md) and [`docs/adr/`](docs/adr/); the domain glossary is in [`CONTEXT.md`](CONTEXT.md).

## The primary integration: MCP (agents consume the tools)

Oda is an **agent-agnostic capability backend**: the 13 tools are consumed
by other agents over MCP. `oda mcp` exposes them as an MCP server (stdio or
streamable-http). The bundled demo agent / web UI are reference front-ends
only; the product line is "any agent mounts Oda's MCP server".

Minimal MCP client check (tools visible over both transports):

```bash
uv run oda mcp --tbox examples/chinook.yaml --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"   # stdio
uv run oda mcp --tbox examples/chinook.yaml --abox <same> --transport streamable-http --host 127.0.0.1 --port 8001
```

### Mounting in pi (AI coding assistant)

pi loads MCP servers through the
[`pi-mcp-adapter`](https://pi.dev/packages/pi-mcp-adapter) extension
(lazy-loaded: tools only connect when used, so no context-window burn):

```bash
pi install npm:pi-mcp-adapter
```

then register the Oda server in a standard MCP file — project-level
`.mcp.json` or user-global `~/.config/mcp/mcp.json` — using the entry from
[`examples/oda-mcp.json`](examples/oda-mcp.json):

```json
{ "mcpServers": { "oda": { "command": "uv", "args": ["run", "oda", "mcp", "--tbox", "examples/chinook.yaml", "--abox", "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"] } } }
```

The 13 tools then appear in pi's toolset (query them via the adapter's
`mcp({ search: ... })` proxy). Any other MCP-capable agent/desktop
(Claude Desktop, Cursor, frameworks with an MCP client) mounts the same
endpoint; a REST fallback remains at `oda serve` (`POST /tools/<name>`).

## Quick start

```bash
# 1. Run the agent demo against the Chinook test data (local Postgres on :55433)
uv run oda demo --tbox examples/chinook.yaml \
  --dsn "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" -v

# 2. Or run the REST API + MCP server
uv run oda serve --tbox examples/chinook.yaml --dsn <same> --api-key dev
uv run oda mcp   --tbox examples/chinook.yaml --dsn <same>

# 3. Or containerize (A-Box Postgres stays external — see compose.yaml)
docker compose up
```

## The agent tools (10)

| Tool | What it does |
|---|---|
| `recall_ontology` | discover relevant concepts (exact + semantic) |
| `expand` | full definition (properties, links, incoming links, row count) |
| `relate` | shortest link chains between two concepts |
| `property_values` | distinct values of a property (with counts) |
| `sample` | a few real instances (data shape peek) |
| `plan_query` | compile an intent into validated candidate DSLs |
| `query_ontology` | fetch data (filters, aggregation, top-N, traverse; optional digest, optional row-level attribution refs) |
| `verify` | re-run a query and check asserted claims |
| `invoke_action` | run a permissioned operation (approval-gated writes; `dry_run` previews SQL effects or the HTTP request) |
| `ontology_domains` | domain index |

## Status

- `docs/SPEC.md` — product spec (accepted; §0 tracks implementation status and deviations)
- `oda validate` — T-Box YAML loader/validator (SPEC §4)
- `oda.query` — query DSL + SQL rewrite engine (SPEC §6), no DB needed
- `oda.query.executor` — executes compiled queries against PostgreSQL, with pagination and T-Box-named result shaping (§6-§9)
- `oda.recall` — hybrid (exact + semantic) T-Box recall backed by pgvector (§7, §11)
- `oda serve` — REST API: the five tools + API-key auth + `GET /metrics` (Prometheus) + structured request logs
- `oda mcp` — MCP server (stdio / streamable-http) with the same five tools
- `oda drift-check` — mapping vs `information_schema` (schema drift, ADR-0005)
- `oda approvals` — write-action approval workflow (ADR-0006)
- HTTP actions execute (auth/headers/body, approval-gated) and the `invoke_action` tool's `dry_run` flag previews SQL effects via a rolled-back transaction and HTTP requests without sending them
- `oda index` / `oda snapshots` — snapshot lifecycle (SPEC §11)
- `oda eval-recall` — golden-set recall evaluation, precision@k/recall@k with CI gates (SPEC §13)
- `oda demo` — reference pull-based agent over any OpenAI-compatible chat endpoint (default: Aliyun MaaS, `ODA_CHAT_MODEL`); interactive TTY sessions get a Textual full-screen TUI, non-TTY falls back to a line REPL; the agent asks `[clarify]` questions instead of guessing when intent is ambiguous, executes independent tool calls in a round concurrently, and answers carry a user-facing grounding section (concepts → query → cited rows → self-check)
- `oda web` — browser front-end for the same demo agent: a chat pane (Markdown + grounding + self-check) and a trace pane side-by-side, trace events streamed over SSE (per-tab in-memory session); runs bare and resolves tbox/abox/chat/embedding in a settings modal
- `oda feedback report` — thumbs-down feedback → candidate alias suggestions; repeatedly-failed agent questions → suggest adding a read action/view; dominant failure modes aggregated by tool × error_code (SPEC §13)
- OpenTelemetry traces: set `ODA_OTEL_ENDPOINT` (OTLP/HTTP) to export tool/service/HTTP spans
- Multi-tenancy: `ODA_TENANTS=tenants.yaml` (per-tenant tbox/DSN/API key/write policy)
- Test dataset: Chinook loaded into a local PostgreSQL (below)

## CLI reference

```text
oda validate [PATH] [--json]                # validate a T-Box
oda serve  [--tbox] [--dsn] [--api-key]     # REST API (set ODA_TENANTS for multi-tenant)
oda mcp    [--tbox] [--dsn] [--transport]   # MCP server (stdio | streamable-http)
oda drift-check [--tbox] [--dsn] [--json]   # schema-drift report
oda approvals list|approve|deny [--dsn]     # write-action approvals
oda index  [--tbox] [--dsn]                 # build the recall index for a snapshot
oda snapshots list|gc [--dsn] [--older-than-days]
oda eval-recall --tbox --dsn --golden golden.yaml [--k 3] [--min-recall 0.8]
oda feedback report [--dsn] [--min-downvotes]
oda demo [--tbox] [--dsn] [--question "..."] [--chat-model ...] [-v|-vv|-vvv]   # reference agent (TUI when interactive, line REPL when piped)
oda web                                                                    # web UI: runs bare; tbox/abox/chat/embedding configurable in the page
```

## Configuration

Engine, service, agent, and TUI parameters are centralized in a YAML file
(see [`oda.config.yaml.example`](oda.config.yaml.example)). Precedence:
**env vars > config file > code defaults**. The active file is
`./oda.config.yaml` by default (`--config <path>` or `ODA_CONFIG` to
override); env overrides use `ODA_<SECTION>_<KEY>` (e.g.
`ODA_RECALL_THRESHOLD`, `ODA_QUERY_MAX_DEPTH`, `ODA_AGENT_MAX_TURNS`).

```bash
cp oda.config.yaml.example oda.config.yaml   # then edit
ODA_RECALL_THRESHOLD=0.6 uv run oda demo      # per-run override
```

Sections: `engine` (statement timeout), `recall` (threshold/token budget/top-k/
cap/hash embedder), `query` (depth/row cap), `relate`, `digest`, `service`
(sample/values limits, feedback thresholds), `agent` (turns/parallelism/
clarifications/chat timeout), `tui` (trace line cap).

## Embedding configuration

The recall embedder is pluggable (SPEC §11): `openai` (OpenAI-compatible
HTTP) or `hash` (deterministic, no endpoint). There are **no code defaults
for the vendor endpoint or model name** — they must come from the config
file, env vars, or a gitignored `.env` (see [`.env.example`](.env.example)):

| Variable | Default |
|---|---|
| `ODA_EMBEDDING_MODEL` | — (required) |
| `ODA_EMBEDDING_BASE_URL` | — (required for `openai`) |
| `ODA_EMBEDDING_API_KEY` | — (required; never commit) |

The vector dimension is probed automatically; switching embedders drops
and rebuilds the pgvector index table.

## Test environment

A dedicated PostgreSQL container holds the Chinook sample database (11 tables, ~16k rows) for executor/integration tests.

| Item | Value |
|---|---|
| Container | `oda-pg` (image `pgvector/pgvector:pg18`, volume `oda_pg_data`) |
| Host port | `127.0.0.1:55433` |
| Connection | `postgresql://postgres:oda@127.0.0.1:55433/chinook` |
| Data source | https://github.com/lerocha/chinook-database (`Chinook_PostgreSql.sql`) |

Reset the database:

```bash
docker exec -i oda-pg psql -U postgres -v ON_ERROR_STOP=1 < Chinook_PostgreSql.sql
```

The Chinook schema is deliberately snake_case with FK columns on the many side (`invoice_line.invoice_id → invoice`, `customer.support_rep_id → employee`), which exercises the projection mapping forms in SPEC §5. `examples/chinook.yaml` covers the whole schema: all 11 tables (incl. the `playlist_track` join), all 43 scalar columns, every foreign key (incl. the self-referential `employee.reports_to`), expression properties, aliases, and read/write/idempotent/HTTP actions.
