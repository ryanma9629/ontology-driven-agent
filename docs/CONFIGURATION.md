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
| Action identity | — | `ODA_ACTIONS_PRINCIPAL_ID` | `actions.principal_id` |
| Action mode grants | — | `ODA_ACTIONS_GRANTS` | `actions.grants` |
| Per-Action preauthorization | — | `ODA_ACTIONS_PREAUTHORIZED` | `actions.preauthorized` |
| Write Action validity periods | — | — | `actions.validity_periods` |
| HTTP reconciliation principals | — | `ODA_ACTIONS_RECONCILERS` | `actions.reconcilers` |

Prefer `abox` / `ODA_ABOX`. `dsn` / `ODA_DSN` remain only as compatibility
aliases.

The blanket `--allow-write-actions` / `ODA_ALLOW_WRITE_ACTIONS=1` bypass is
retired and rejected. Action grants default to empty, including read Actions.
Preauthorization removes the review step only for named Actions; it never
grants permission by itself. Use `preview`, `execute`, and `status` explicitly:

```yaml
actions:
  principal_id: service:catalog
  grants:
    Customer.lookup_invoices: [preview, execute, status]
  preauthorized: []
  reconcilers: []
  statement_timeout_ms: 5000
  lock_timeout_ms: 1000
  max_affected_rows: 100
  max_input_bytes: 65536
  max_output_bytes: 1048576
  max_http_timeout_seconds: 30
  max_http_response_bytes: 1048576
```

The API key identifies a service principal, not the human using an Agent.
For `ODA_TENANTS`, configure service-level `action_grants` for permitted read
Actions and (when the service host reconciles HTTP Actions)
`action_reconcilers` per tenant. Service keys cannot prepare or execute write
Actions. A separate `action_review_api_key` grants
administrative review under `action_review_principal_id` (default
`reviewer:<tenant>`); it must differ from the worker key and principal. Both
credentials share the same tenant service. Reviewer keys must never be given
to Agents or put in tool arguments. API-key rotation should retain the same
principal ID to retain owner-scoped access to historical invocations.
The review key can inspect historical Invocations but cannot make approval
decisions. The local `oda approvals` command likewise supports inspection,
not approval or denial.

Tenant deployments protect write Actions by default and reject
`require_employee_for_writes: false`. For employee-initiated writes over REST
or HTTP MCP, grant only the Agent application IDs allowed to prepare each Action:

```yaml
tenants:
  acme:
    tbox: examples/chinook/tbox.yaml
    dsn: postgresql+psycopg://...
    api_key: service-key
    require_employee_for_writes: true
    action_client_grants:
      sales-agent:
        Track.set_unit_price: [preview, execute, status]
    action_review_separation_of_duties: [Track.set_unit_price]
    action_validity_periods:
      Track.set_unit_price:
        approval_seconds: 900
        execution_seconds: 300
    preauthorized_actions: []
```

`approval_seconds` starts when a non-preauthorized write Invocation is prepared;
approval at or after that deadline is rejected. `execution_seconds` starts when
approval makes it ready; execution at or after that deadline is rejected. Both
values are positive integer seconds and are configured independently per Action.
An omitted approval period retains the existing 900-second approval deadline.
An omitted execution period retains that same original deadline rather than
extending it after review. Preauthorized writes do not have an approval period;
their prepared intent retains the 900-second limit unless an execution period
is explicitly configured. Status reports the deadline relevant to the current
phase. Neither replay nor approval refreshes a frozen preparation deadline.

SQL writes recheck current permission, Action definition, and relevant database
state inside the execution path. HTTP writes cannot configure an approval period
over 900 seconds or a separate post-approval execution period unless a deployment
adapter implements read-only `validate_frozen_target(record, resolved)` and
returns `True` after comparing the current external target with the frozen
intent. Oda calls that method
immediately before HTTP dispatch and rejects a failed or unavailable check;
it cannot make the external system's state check and write atomic. Operators
must choose HTTP validity periods accordingly.

Set `ODA_ACTION_AUTH_ISSUER`, `ODA_ACTION_AUTH_AUDIENCE`,
`ODA_ACTION_AUTH_INTROSPECTION_URL`, `ODA_ACTION_AUTH_PERMISSION_URL`,
`ODA_ACTION_AUTH_CLIENT_ID`, `ODA_ACTION_AUTH_CLIENT_SECRET`, and
`ODA_ACTION_AUTH_PERMISSION_TOKEN` on the service host. The issuer and both
endpoints must use HTTPS; the audience must match the enterprise access
token's `aud` claim. The service refuses to start when employee application
grants are configured but these settings are incomplete. Without an enterprise
authentication integration, service-key reads remain available while writes
fail closed. Keep the credentials in a secret manager.

The REST client sends the enterprise access token in `Authorization: Bearer`.
The token is introspected by the enterprise authorization server and must be
active, unexpired, issued by the configured issuer, intended for Oda, and
identify the employee (`sub`), Agent application (`client_id`), and tenant
(`tenant_id`). Oda asks the configured enterprise permission endpoint for a
fresh employee decision for that tenant, Action ID, and mode. Its JSON
response must contain `{"allow": true}`. Network errors and non-allow
responses deny admission. The permission endpoint is a deployment-owned
adapter to the enterprise PDP; its service token is never supplied by the
Agent. Oda also enforces the configured application grant. The employee owns
the durable Invocation, while the application ID is separately recorded for
review. The access token itself is not stored in the Invocation ledger.

For protected Streamable HTTP MCP, run one tenant's server using the same
`ODA_TENANTS` policy and `ODA_ACTION_AUTH_*` settings as REST. Set
`ODA_MCP_RESOURCE_URL` to the public HTTPS MCP endpoint (including `/mcp`),
then start `oda mcp --transport streamable-http --tenant acme`. Oda publishes
OAuth Protected Resource Metadata at
`/.well-known/oauth-protected-resource/mcp`; unauthenticated or invalid-token
requests receive HTTP 401 with a `WWW-Authenticate` link to that metadata.
The metadata advertises the configured enterprise issuer, whose OAuth
authorization metadata and login flow are owned by the enterprise. The MCP
client obtains an ODA-audience token there and sends it in the HTTP
`Authorization: Bearer` header; credentials and asserted user identity are
not `invoke_action` arguments. The service API key remains valid for MCP
reads but cannot authorize a protected write. Stdio MCP has no employee
transport identity and cannot perform protected writes.

For a protected write that is not preauthorized, the requesting employee
prepares the Action and submits it with `execute`; the Invocation becomes
`pending_approval`. A separate reviewer uses
`GET /admin/actions/invocations/{invocation_id}` to inspect the fixed target,
arguments and prospective change, then
`POST /admin/actions/invocations/{invocation_id}/decision` with
`{"decision":"approve"}` or `{"decision":"deny"}`. The reviewer sends their
own ODA-audience enterprise token in `Authorization: Bearer`, not a shared
review key. Oda introspects that token and asks the enterprise permission
endpoint for `mode: review` on the Action ID at each request, including the
decision. The permission endpoint decides reviewer eligibility;
`action_review_separation_of_duties` additionally rejects self-approval for
the listed Action IDs. Without that list, Oda does not impose self-approval
separation. The decision records the reviewer's stable enterprise identity and
time; neither decision writes business data. A denial is terminal, while
approval leaves the Invocation ready for the original requesting employee to
execute. The administrative list route remains available to the legacy
reviewer key for operational inspection, not human approval.

Employee-initiated writes start with REST or HTTP MCP `preview`. The same employee
may later send `execute` with only the returned `invocation_id` through another
granted Calling principal. Oda introspects each request's token and checks the
current enterprise permission and the current application's grant before dispatch.
`status` by ID is likewise employee-owned and requires a grant for the current
Calling principal. A new direct
`execute` with business arguments is not an employee entry point. The
deployment must explicitly list preauthorized Actions to execute without an
independent review; all other protected writes remain pending approval.
Execution also checks the frozen target and arguments, current Action
definition, relevant business state, and Invocation expiry. Replaying a
completed Invocation returns its durable result without repeating the effect.
Service-key and stdio MCP write paths remain blocked for protected tenants;
granted read Actions remain available with service keys.

HTTP Action bindings require a deployment-owned adapter registered for the
exact Action ID. Embedder code may pass that mapping to `OdaService`; packaged
deployments may expose zero-argument factories through the fixed
`oda.action_http_adapters` Python entry-point group. The T-Box, public tool
input, and Agent never choose adapter code or credentials. A missing adapter
returns a recorded configuration failure without contacting the URL.

`max_http_timeout_seconds` caps each declared HTTP timeout (default 30
seconds); `max_http_response_bytes` caps provider response capture (default 1
MiB). A confirmed remote success with an oversized or invalid declared output
still records `succeeded/applied`, but makes no result available. List service
host reconciliation identities in `actions.reconcilers`; this role is not an
Action grant and is never available through public tool arguments.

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
