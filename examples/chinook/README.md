# Chinook demo

This directory contains the complete Oda demo setup for the Chinook sample
database:

- `tbox.yaml` — the ontology T-Box mapped to Chinook's PostgreSQL schema.
- `recall_golden.yaml` — golden queries for `oda eval-recall`.
- `demo_questions.yaml` — objective, analysis, and boundary question regions for evaluation.
- `eval-demo.sh` / `eval_demo.py` — Chinook-only demo trace runner.
- `mcp-client.example.json` — optional configuration for mounting Oda into an external MCP client.
- `bootstrap.sh` — reproducible local setup for the Chinook PostgreSQL database.

The Chinook SQL dump is intentionally not committed to this repository. The
bootstrap script downloads the pinned upstream release, verifies its SHA256
checksum, loads it into PostgreSQL, moves the Chinook business tables into the
`chinook` schema, and enables the `vector` extension.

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
schema:    chinook
user:      postgres
password:  oda
```

After the script finishes, the A-Box DSN is:

```text
postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook
```

The DSN points at database `chinook`; the mapped business tables live under
schema `chinook`, for example `chinook.album`, `chinook.track`, and
`chinook.invoice_line`. The `public` schema is not used for Chinook business
tables.

`scenario.yaml` declares this T-Box/A-Box pair for the Web Demo scenario
picker. Start `uv run oda demo` and select **Chinook music store** from the
top-bar scenario menu to apply it.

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

Use `-vv` for CLI trace summaries plus formatted JSON event details.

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

## Collect demo tool-failure reports

Use the Chinook example script to batch-run objective demo questions and write
a complete JSON report. This tracks tool-call failures and actual tool repairs,
per-question wall time, per-call LLM and tool duration, and provider-reported
token usage during agent execution. It does not judge whether the final
natural-language answer is correct.

```bash
bash examples/chinook/eval-demo.sh \
  --suite objective \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --json examples/chinook/eval-report.json
```

Available regions are `objective` (default), `analysis`, and `boundary`; select
one with `--suite <region>`. Use `--questions <path>` only when you want to run
a custom flat questions YAML instead of a bundled region.

The bundled objective questions follow the loaded Chinook fixture: invoice
dates span 2021 through 2025, so the annual-sales question uses that window
rather than the dates used by older Chinook distributions.

The report uses `format_version: 2`. Token counters are emitted only when the
chat provider returns OpenAI-compatible `usage`; missing usage is counted
explicitly and is never replaced by a character-based estimate. The report has
no cost estimate because model pricing, cache treatment, and reasoning-token
charges are provider-specific. It contains no API keys, HTTP headers, physical
SQL, or complete tool results.

## Verify the Action lifecycle safely

The Chinook T-Box includes production-shaped Action inspection and output
contracts. To exercise the complete durable lifecycle without changing a
Chinook business table, run the bundled read-Action demo:

```bash
uv run python examples/chinook/action_demo.py \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

It previews and executes `Customer.lookup_invoices` for customer `1`, then
prints the lifecycle records. It writes only invocation metadata in Oda's
`oda` schema; no write Action is granted to the demo identity. CI runs it
after seeding Chinook.

To exercise `Track.set_unit_price` on a disposable Chinook database, configure
an `ODA_TENANTS` entry with `action_client_grants` for the Agent application,
`action_review_separation_of_duties` for the Action, and per-Action validity
periods as shown in [Action authentication](../../docs/CONFIGURATION.md).
The service host needs an ODA-audience enterprise token introspection endpoint
and permission endpoint (`ODA_ACTION_AUTH_*`); a shared service key is not an
employee credential. The requester previews the fixed price, submits the
Invocation for review, and later explicitly executes its `invocation_id` with
a fresh employee token. A different employee approves through the REST review
endpoint using their own token. Approval does not change the price, and Oda
does not send approval tasks, Agent reminders, or workflow callbacks.

The report includes a record for every question (including its answer, tool
attempts, and structured failures), plus a summary for every public ODA tool —
including tools called zero times. The summary records calls, failures, and
repairs. A repair means that, after a failed call, a later call to the same
tool succeeds with a matching normalized request; only presentation controls
(`digest`, `include_refs`) may differ. A changed SQL statement, parameters, or
query mode is recorded as a later tool success, not proof that the earlier
failure was repaired. An answer produced after a failure is not counted as a
repair by itself. The summary also identifies questions with
unrepaired calls, `wound_down` outcomes, per-question failure modes, and any
of three high-value objective traces that miss their required `answer` outcome
or have an unrepaired tool call. These are trace-quality signals, not a judge
of natural-language answer correctness.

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
readiness, lists the 9 MCP tools, and runs one `find_ontology_entities` call.

Copy the generated JSON into Claude Desktop, Cursor, pi, or another
MCP-capable client's configuration file. You can also start from
`examples/chinook/mcp-client.example.json`, then adjust paths and the A-Box
DSN if your setup differs from the default local Chinook database.

For more consistent ontology-driven behavior, an Agent Skills-compatible client
can also load the optional repository Skills: `oda-ontology-discovery`,
`oda-abox-analysis`, and `oda-conversation-context` under
[`skills/`](../../skills/). These are client-side instructions; they are not
part of the MCP server configuration.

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
