# Oda configuration

Oda configuration can come from CLI flags, environment variables, or a YAML
config file.

Precedence:

```text
CLI flags > environment variables > config file > code defaults
```

The default config file path is `./oda.config.yaml`. Override it with
`--config <path>` or `ODA_CONFIG`.

Start from the example:

```bash
cp oda.config.yaml.example oda.config.yaml
```

## Core service settings

| Setting | CLI | Environment | Config key |
|---|---|---|---|
| T-Box YAML path | `--tbox` | `ODA_TBOX` | `tbox` |
| A-Box PostgreSQL DSN | `--abox` | `ODA_ABOX` | `abox` |
| Legacy A-Box DSN alias | `--dsn` | `ODA_DSN` | `dsn` |
| Write-action bypass | `--allow-write-actions` | `ODA_ALLOW_WRITE_ACTIONS=1` | tenant-specific policy |

Prefer `abox` / `ODA_ABOX`. `dsn` / `ODA_DSN` remain only as compatibility
aliases.

Example:

```yaml
tbox: examples/chinook/tbox.yaml
abox: postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook
```

## Embeddings

Semantic recall requires an OpenAI-compatible embedding endpoint. There are no
hard-coded vendor defaults.

| Environment variable | Config key | Required |
|---|---|---|
| `ODA_EMBEDDING_MODEL` | `embedding.model` | yes |
| `ODA_EMBEDDING_BASE_URL` | `embedding.base_url` | yes |
| `ODA_EMBEDDING_API_KEY` | `embedding.api_key` | yes |

Example:

```yaml
embedding:
  model: text-embedding-model
  base_url: https://your-embedding-endpoint/v1
  api_key: null
```

Do not commit real API keys. Put secrets in `.env`, environment variables, or
your deployment secret manager.

The vector dimension is detected automatically. If the embedding model changes,
rebuild the recall index:

```bash
uv run oda index --tbox <tbox.yaml> --abox <postgres-dsn>
```

## Reference demo agent settings

These settings are demo-only. `oda serve` and `oda mcp` expose ontology tools
to an external agent; that agent and its MCP client provide the LLM. The Oda
service layer itself does not need a chat model.

`oda demo` uses an OpenAI-compatible `/chat/completions` endpoint:

| Environment variable | Config key | Required for `oda demo --cli` / ask in Web demo |
|---|---|---|
| `ODA_CHAT_MODEL` | `chat.model` | yes |
| `ODA_CHAT_BASE_URL` | `chat.base_url` | yes |
| `ODA_CHAT_API_KEY` | `chat.api_key` | yes |
| `ODA_CHAT_TIMEOUT` | `agent.chat_timeout` | no |
| `ODA_MAX_TURNS` | `agent.max_turns` | no |

Other `agent.*` fields, such as `max_parallel_tools` and
`max_clarifications`, also apply only to the bundled reference demo agent.
They are not service admission controls and are not required for MCP/REST
deployments.

## Optional external Agent Skills

The repository's [`skills/`](../skills/) directories are client-side guidance
for using the Oda MCP/REST contract. Load the relevant `SKILL.md` files through
the external Agent's Skill mechanism; Oda does not read, configure, or serve
them. They require no Oda environment variables and no `chat.*` settings.

## Engine and connection pool

```yaml
engine:
  statement_timeout_ms: 5000
  pool_size: 5
  max_overflow: 5
  pool_timeout_seconds: 10
  pool_recycle_seconds: 1800
  pool_pre_ping: true
```

These settings control PostgreSQL statement timeout and SQLAlchemy connection
pool behavior.

## Query budgets

```yaml
query:
  max_rows: 100
  max_offset: 10000
  max_response_bytes: 1048576
```

Modeled SQL validates every `LIMIT` against `max_rows` and every `OFFSET`
against `max_offset`; excesses return `query_too_expensive`. The executor also
enforces the row and response-byte budgets and returns `truncated: true` when
it trims a response. Execution metadata identifies the `effective_limit` and
`truncation_reasons` (`row_limit` or `response_bytes`).

`query_abox(mode="validate")` has no configuration switch: it always uses the
active query budgets and compiles without database I/O. Agents may provide
`expected_schema_ver`, obtained from ontology discovery or inspection, to
require the active T-Box content hash. It is a semantic precondition, not a
database snapshot or a session mechanism.

## Rate limits

```yaml
rate_limit:
  enabled: true
  requests_per_minute: 120
  burst: 30
  max_concurrent_requests: 16
  max_concurrent_queries: 4
  max_concurrent_actions: 2
```

Rate limits are per tenant and in-process in this version.

## Recall, relate, digest, and demo-agent limits

```yaml
recall:
  threshold: 0.4
  token_budget: 2000
  top_k: 8
  hard_cap: 16

relate:
  max_path_depth: 4
  max_paths: 20

digest:
  max_distinct: 50
  max_values: 20

agent:
  max_turns: 8
  max_parallel_tools: 4
  max_clarifications: 2
  chat_timeout: 300
```

The `agent` block above is demo-only. The other blocks are service/tool
settings.

## Multi-tenancy

For REST deployments, set `ODA_TENANTS` to a tenants YAML file. Each tenant can
have its own T-Box, A-Box DSN, API key, and write policy.

Single-tenant local development can use `--api-key dev` on `oda serve` instead.

## Local `.env`

`oda demo`, `oda mcp`, and service construction load `.env` where applicable.
For MCP/REST service use, configure T-Box, A-Box, embedding, and service
limits; do not configure `chat.*` unless you also use `oda demo`. Optional
external Agent Skills are configured by the Agent client, not in `.env`.
Use `.env.example` as a template:

```bash
cp .env.example .env
```

Do not commit `.env`.
