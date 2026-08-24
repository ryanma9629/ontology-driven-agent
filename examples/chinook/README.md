# Chinook demo

This directory contains the complete Oda demo setup for the Chinook sample
database:

- `tbox.yaml` — the ontology T-Box mapped to Chinook's PostgreSQL schema.
- `recall_golden.yaml` — golden queries for `oda eval-recall`.
- `mcp-client.example.json` — optional configuration for mounting Oda into an external MCP client.
- `bootstrap.sh` — reproducible local setup for the Chinook PostgreSQL database.

The Chinook SQL dump is intentionally not committed to this repository. The
bootstrap script downloads the pinned upstream release, verifies its SHA256
checksum, loads it into PostgreSQL, and enables the `vector` extension.

## One-command setup

From the repository root:

```bash
bash examples/chinook/bootstrap.sh
```

Default database settings:

```text
container: oda-pg
image:     pgvector/pgvector:pg18
host:      127.0.0.1
port:      55433
database:  chinook
user:      postgres
password:  oda
```

After the script finishes, the A-Box DSN is:

```text
postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook
```

## Run the demo

Web UI, the default demo mode:

```bash
uv run oda demo \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

The Web UI includes a read-only ontology modal. It shows the current T-Box
domains, concepts, properties, links, and actions, plus the A-Box table/column
structure used by the demo. It does not show sample rows or business data.

One-line form:

```bash
uv run oda demo --tbox examples/chinook/tbox.yaml --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

CLI REPL:

```bash
uv run oda demo --cli \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  -v
```

Both demo modes require chat and embedding configuration through
`oda.config.yaml`, `.env`, or `ODA_*` environment variables. Chat settings are
only for this reference demo agent; MCP/REST service mode gets the LLM from the
external agent client. The database setup script only recreates the Chinook
A-Box source.

Configuration details: [`docs/CONFIGURATION.md`](../../docs/CONFIGURATION.md).

Validate and lint the example T-Box:

```bash
uv run oda validate examples/chinook/tbox.yaml --strict
uv run oda tbox-lint examples/chinook/tbox.yaml
```

## Collect demo tool-failure traces

Use `oda demo trace` to batch-run objective demo questions and write one JSON
record per question. This is for tracking tool-call failures, retry recovery,
and fatal failures during agent execution. It does not judge whether the final
natural-language answer is correct.

```bash
uv run oda demo trace examples/chinook/demo_questions.yaml \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --jsonl runs/chinook-demo-trace.jsonl
```

Each JSONL row includes the question id, final answer text, total tool calls,
failed tool calls, recovered/fatal counts, and structured failure details
including tool name, arguments, error code, message, hint, and retry status.

## Mount Oda from an external MCP client

`mcp-client.example.json` is optional. It is not needed for `oda demo`; use it
only when an external MCP client or desktop app should mount Oda as a tool
server.

Generate the client entry from your active settings:

```bash
uv run oda mcp --print-config \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

The generated JSON includes the current repository directory in the `uv`
command, so desktop clients can launch the local MCP server from outside the
repository.

Then validate the complete integration path:

```bash
uv run oda mcp smoke-test \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

The smoke test prints the MCP client JSON, checks the T-Box/A-Box/pgvector
readiness, lists the 13 MCP tools, and runs one `recall_ontology` call.

Copy the generated JSON into Claude Desktop, Cursor, pi, or another
MCP-capable client's configuration file. You can also start from
`examples/chinook/mcp-client.example.json`, then adjust paths and the A-Box
DSN if your setup differs from the default local Chinook database.

MCP and service operations: [`docs/OPERATIONS.md`](../../docs/OPERATIONS.md).

## Evaluate recall

```bash
uv run oda eval-recall \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --golden examples/chinook/recall_golden.yaml
```

`eval-recall` uses the same embedding configuration as the service, so it also
requires `ODA_EMBEDDING_MODEL`, `ODA_EMBEDDING_BASE_URL`, and
`ODA_EMBEDDING_API_KEY` unless those are present in `oda.config.yaml`.

T-Box authoring guidance: [`docs/AUTHORING_TBOX.md`](../../docs/AUTHORING_TBOX.md).

## Manual setup

If you already have PostgreSQL with pgvector running, skip Docker startup and
load into the database identified by `PGHOST`, `PGPORT`, `PGUSER`, and
`PGPASSWORD`:

```bash
PGHOST=127.0.0.1 PGPORT=5432 PGUSER=postgres PGPASSWORD=oda \
  bash examples/chinook/bootstrap.sh --skip-docker
```

CI uses the same path with `--skip-docker --skip-oda-checks`.

## Troubleshooting

- Port `55433` is already in use: set `PGPORT` before running the script.
- Container `oda-pg` already exists: the script starts or reuses it.
- Demo page opens but the agent cannot answer: check chat and embedding
  settings, not the Chinook database.
- Recall evaluation fails before scoring: check embedding configuration and
  that PostgreSQL can create the `vector` extension.
