# ontology-driven-agent

Oda is an ontology service layer for agents. It lets an agent discover the
business concepts in a T-Box, retrieve grounded A-Box evidence through
read-only Modeled SQL, and invoke permissioned actions through a stable tool
contract. Semantic Rules [experimental] are retrievable business definitions
that guide ordinary Modeled SQL evidence gathering; Oda does not execute Rules
as a separate rule engine.

The main product form is an MCP / REST backend. The Web and CLI demo agent are
reference front-ends for testing the service locally.

An external Agent owns conversation state and may optionally preflight a query
with `query_abox(mode="validate")`. The Web and CLI Reference Agent always
preflight a newly authored statement before A-Box execution, and require a new
preflight when its Modeled SQL, parameters, or expected T-Box snapshot changes.
Preflight compiles the query without accessing business data; use the discovered
`schema_ver` as `expected_schema_ver` to reject a query authored against a
different active T-Box. Validation is not data evidence and does not replace
execution.

Oda is currently a working framework and demo for an ontology service layer,
not a complete industrial-grade ontology platform. It intentionally focuses on
the core service contract, T-Box grounding, safe Modeled SQL A-Box access, and
local reproducibility; production hardening and broader backend coverage should
be added according to deployment needs.

## Five-minute start

Prerequisites: Python 3.12+, `uv`, Docker, and an OpenAI-compatible embedding
endpoint. The demo agent also needs an OpenAI-compatible chat endpoint.

```bash
# 1. Load the Chinook example database into local PostgreSQL + pgvector
bash examples/chinook/bootstrap.sh

# 2. Configure embeddings and, if using the demo, chat
cp .env.example .env
# edit .env or use oda.config.yaml

# 3. Validate the example ontology
uv run oda validate examples/chinook/tbox.yaml --strict
uv run oda tbox-lint examples/chinook/tbox.yaml

# 4. Start the Web demo
uv run oda demo \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

The demo opens at `http://127.0.0.1:8002` by default. The Web UI includes a
read-only ontology modal for browsing the loaded T-Box definitions and A-Box
database structure without exposing data rows. Use the line REPL instead:

```bash
uv run oda demo --cli \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  -v
```

Use `-vv` for CLI trace summaries plus formatted JSON event details.

To batch-run the `objective` Chinook question region and collect a tool-failure,
timing, and provider-token report:

```bash
bash examples/chinook/eval-demo.sh \
  --suite objective \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --json examples/chinook/eval-report.json
```

Detailed Chinook setup: [examples/chinook/README.md](examples/chinook/README.md).

## Deploy the full service with Chinook

For a new Docker host, use the interactive deployment wizard. It deploys the
REST service, Streamable HTTP MCP service, durable Action metadata, and Recall;
Chinook is the default example T-Box/A-Box.

```bash
bash scripts/deploy-chinook-wizard.sh
```

The wizard writes deployment values and secrets to `.env.chinook-deploy`, which
is ignored by git. Both network services bind to `127.0.0.1`; put them behind
an authenticated reverse proxy before exposing them outside the host.

## Mount Oda as an MCP server

Generate a client config from the current repository:

```bash
uv run oda mcp --print-config \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

Run the integration smoke test before pasting the JSON into Claude Desktop,
Cursor, pi, or another MCP-capable client:

```bash
uv run oda mcp smoke-test \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

The smoke test prints the MCP client JSON, checks T-Box/A-Box/pgvector
readiness, lists the 9 tools, and runs one `find_ontology_entities` call.

## Run the service

REST:

```bash
uv run oda serve \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --api-key dev
```

MCP over stdio:

```bash
uv run oda mcp \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
```

MCP over streamable HTTP:

```bash
uv run oda mcp \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --transport streamable-http \
  --host 127.0.0.1 \
  --port 8001
```

For employee-initiated write Actions, configure `ODA_TENANTS`, the
`ODA_ACTION_AUTH_*` enterprise identity settings, and the public HTTPS
`ODA_MCP_RESOURCE_URL` ending in `/mcp`; start one tenant with
`oda mcp --transport streamable-http --tenant <tenant>`. See
[Action authentication](docs/CONFIGURATION.md) for
the policy and OAuth discovery contract.

## What agents get

Oda exposes 9 ontology tools:

| Area | Tools |
|---|---|
| Discover | `find_ontology_entities`, `list_ontology_entities`, `find_properties` |
| Understand | `get_ontology_entity`, `find_entity_paths`, `inspect_abox` |
| Analyze | `get_modeled_sql_recipe`, `query_abox` (execute or statically validate read-only Modeled SQL) |
| Act | `invoke_action` (required `preview`, `execute`, or `status` mode) |

The full agent-facing contract is generated in [docs/TOOLS.md](docs/TOOLS.md).

Actions require explicit grants and migrated metadata. Trusted approval does
not execute a write; the invocation owner continues it explicitly. The durable
providers support PostgreSQL and adapter-gated HTTP actions; uncertain HTTP
writes are never retried. See [Action status](docs/ACTION_IMPLEMENTATION_STATUS.md).

## Agent skills

The MCP contract describes the available calls; the optional, client-side
Skills describe how an external Agent should sequence them. Load the relevant
`SKILL.md` directories through a compatible Agent Skills mechanism. They do
not change Oda service configuration and do not require a demo chat model.

- [skills/oda-ontology-discovery](skills/oda-ontology-discovery/SKILL.md) — discover and validate business concepts before querying data.
- [skills/oda-abox-analysis](skills/oda-abox-analysis/SKILL.md) — plan evidence-backed A-Box analysis and recover from query failures.
- [skills/oda-conversation-context](skills/oda-conversation-context/SKILL.md) — preserve cohort and filter bindings across follow-up questions.

## Documentation

- [docs/TOOLS.md](docs/TOOLS.md) — agent-facing tool contract.
- [docs/MODELED_SQL_RECIPES.md](docs/MODELED_SQL_RECIPES.md) — public query
  patterns, preflight, and evidence boundaries.
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — config file, environment variables, embeddings, chat, tenants, and runtime limits.
- [docs/OPERATIONS.md](docs/OPERATIONS.md) — REST/MCP serving, readiness, metrics, snapshots, drift checks, approvals, T-Box linting, and recall evaluation.
- [docs/AUTHORING_TBOX.md](docs/AUTHORING_TBOX.md) — how to design a T-Box as a business ontology rather than a database mirror, including semantic Rules [experimental].
- [skills/](skills/) — optional client-side guidance for using the MCP tools as an ontology-driven Agent.
- [examples/chinook/README.md](examples/chinook/README.md) — reproducible demo setup.

## Development

```bash
uv run pytest -q
uv run oda docs check
```

Generated tool docs are checked into git. If a tool schema changes, run:

```bash
uv run oda docs sync
```
