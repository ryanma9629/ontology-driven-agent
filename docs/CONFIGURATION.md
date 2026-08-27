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
  max_depth: 4
  max_rows: 100
  max_offset: 10000
  max_projection_columns: 30
  max_traverse_links: 4
  max_deferred_traverse_rows: 500
  max_response_bytes: 1048576
```

Static excesses return `query_too_expensive`. Runtime trimming returns
`truncated: true` with `truncation_reasons`.

## Rule evaluation budgets [experimental]

Executable Rules use the same configured service process, but have independent
hard bounds. Configure them under `rules` or with the matching `ODA_RULES_*`
environment variable. Environment values override the YAML value.

| Config key | Environment variable | Default | Bound |
| --- | --- | ---: | --- |
| `rules.max_steps` | `ODA_RULES_MAX_STEPS` | 12 | Query, dependent-Rule, and set-composition steps per evaluation. |
| `rules.max_dependency_depth` | `ODA_RULES_MAX_DEPENDENCY_DEPTH` | 5 | Nested Rule dependency depth. |
| `rules.max_subjects_per_call` | `ODA_RULES_MAX_SUBJECTS_PER_CALL` | 1000 | Explicit scoped subjects accepted in one call. |
| `rules.max_intermediate_rows` | `ODA_RULES_MAX_INTERMEDIATE_ROWS` | 10000 | Cumulative intermediate subject-set rows. |
| `rules.max_matches_per_page` | `ODA_RULES_MAX_MATCHES_PER_PAGE` | 500 | Maximum unscoped match-page size. |
| `rules.timeout_seconds` | `ODA_RULES_TIMEOUT_SECONDS` | 30 | Wall-clock evaluation deadline in seconds. |

```yaml
rules:
  max_steps: 12
  max_dependency_depth: 5
  max_subjects_per_call: 1000
  max_intermediate_rows: 10000
  max_matches_per_page: 500
  timeout_seconds: 30
```

Exceeding a Rule execution bound returns `rule_evaluation_incomplete`; Oda does
not return a complete-looking decision from a truncated intermediate result.
`limit` on an unscoped `evaluate_rule` request is also capped by
`rules.max_matches_per_page`.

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
limits; do not configure `chat.*` unless you also use `oda demo`.
Use `.env.example` as a template:

```bash
cp .env.example .env
```

Do not commit `.env`.
