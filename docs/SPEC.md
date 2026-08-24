# ontology-driven-agent — Specification

Status: accepted (grilling session consensus). Companion to the glossary in [`../CONTEXT.md`](../CONTEXT.md) and the decision log in [`./adr/`](./adr/).

## 0. Implementation status and deviations

Implemented (see [`../README.md`](../README.md) for the current CLI surface):

- T-Box loader/validator (`oda validate`, `oda validate --strict`) — §4
- Query DSL + SQL rewrite + executor with pagination (`oda.abox.query`) — §6, §9
- Read-only source database inspection (`oda inspect-db`) for T-Box authoring inputs — §3
- Hybrid recall over pgvector (`oda.context.recall`), pluggable embedder (`openai`/`hash`) — §7, §11
- REST + MCP transports with 13 agent-facing tools and the §8 envelope — §7, §8
- T-Box retrieval: `relate` (path search), `property_values` (value domains),
  `sample` (instance peek), `property_lookup` (field ownership),
  `list_concepts` (domain browsing), `column_stats` (data-shape statistics),
  `plan_query` (grounded query authoring), `verify` (claim verification),
  `query_ontology.digest` (result summary) — §7
- Query DSL: aggregation (`group_by`/`aggregate`/`having`), `top_n` per group,
  `distinct`, `median`, 1:N/M:N N+1 traverse — §6
- Multi-tenancy with API-key auth (`ODA_TENANTS`) — §12
- Action audit (writes mandatory, failures recorded via savepoints), approval flow (`oda approvals`), idempotency keys — §10, §13, ADR-0006
- Snapshot registry + GC (`oda index`, `oda snapshots`) — §11, ADR-0005
- Schema-drift checks (`oda drift-check`) and query-time `schema_drift` mapping — §9, ADR-0005
- Statement timeout (default 5000 ms) with `timeout` error mapping — §9
- Per-tool metrics (`GET /metrics`, Prometheus text) + structured JSON request logs — §13
- OpenTelemetry traces (`ODA_OTEL_ENDPOINT`; tool/service/HTTP spans) — §13
- Recall feedback endpoint (`POST /feedback/recall`) for semantic-quality signals — §13
- Reference pull-based demo agent (`oda demo`, OpenAI-compatible chat) with
  Web UI by default and `--cli` for line REPL sessions — §3, F1-B
- Answer-level attribution (`query_ontology.include_refs`: per-row `row_key` +
  query `fingerprint` + `schema_ver`, query-level for aggregations) and a
  post-hoc answer self-checker in the demo agent (numeric claims verified /
  contradicted / unverifiable against the rows the query returned) — §7
- Interactive quality in the demo agent: `[clarify]` turns (the agent asks a
  concise question instead of guessing when intent is ambiguous; the user's
  answer continues the task; capped at two per conversation) and an automatic
  user-facing grounding section (concepts → query → cited rows → self-check) — §3
- Parallel tool execution in the demo agent: multiple independent tool calls
  in one message round run concurrently (bounded at 4 workers), with results
  attached in the original call order; service init paths and metrics are
  lock-guarded for thread safety — §3
- HTTP action execution (replacing the v1 interface-only status): effects call
  the configured URL with injected auth/headers and a `$placeholder` body,
  gated by the same approval/audit/idempotency pipeline as SQL writes — §10, §14
- Action dry-run preview: `invoke_action(dry_run=true)` runs SQL effects inside
  a rolled-back transaction (exact rowcount/preview rows, zero side effects)
  and returns the request an HTTP effect would send, without sending it — §10
- Failure self-healing (F2): the demo agent retries a failed tool call once
  with corrected arguments before switching approach (prompt rule), while
  failure-mode records remain internal semantic-quality signals — §13
- ADR-0009: sessions, conversation history, and user memory are explicitly
  outside the service boundary (agents manage their own context); the service
  keeps only semantic-quality memory (feedback, failure modes, eval) — §3, §12
- Central configuration: `oda.config.yaml` (`oda.runtime.config`) +
  `ODA_<SECTION>_<KEY>` env
  overrides) parameterizes the engine (recall/query/relate/digest), service
  limits, and agent loop; code defaults unchanged — §9, §11
- Web UI (`oda demo --web`): a browser front-end for the demo agent with a chat
  pane and a trace pane side by side; trace events stream over SSE, one
  in-memory Conversation per tab — §3
- Recall golden-set evaluation (`oda eval-recall`, precision@k/recall@k, CI gates) — §13

Deviations from this document, as implemented:

- **`internal_error` error code added** — the §8 list gains one code for unexpected failures; `db_error` is reserved for database-originated errors and is always sanitized.
- **`http_error` error code added** — HTTP action failures (transport errors, non-2xx responses) use this code; it is never sanitized.
- **Inline `traverse` only for 1:1/N:1 links**; 1:N/M:N traversal is executed
  as a follow-up (N+1) query and returned as a list under the link name.
- **Filtering by the instance key is always allowed** even when the key is not a declared property.
- **Exact-match vocabulary is `name` + `aliases` only** — property/link/action names participate semantically, never as exact hits (prevents a query word that coincides with a link name from hijacking the top slot).
- **`ontology_domains` is always on** in v1 (the opt-in flag is not yet implemented).
- **MCP auth** — stdio trusts the local process; streamable-HTTP MCP inherits the REST API key when mounted, otherwise runs per-tenant.
- **Snapshot GC is age-based** — service-side session-pinning is out of scope per ADR-0009.
- **Raw SQL expression properties are not alias-safe** — an expression like
  `first_name || ' ' || last_name` is emitted unqualified, so it is
  ambiguous inside self-referential joins (e.g. `Employee.reports_to`);
  use views or qualified names for such cases.

## 1. Purpose and scope

ontology-driven-agent is a **general-purpose, ontology-driven agent** product. It lets an agent query a project's ontology at runtime and inject the relevant schema and data into its context, so the agent can write reports, make decisions, and call tools grounded in a shared domain model.

It is **not** a natural-language-to-SQL / text-to-SQL product. The ontology is the agent's *world model*, not a thin BI semantic layer. ontology-driven-agent is agent-agnostic: it hosts no agent of its own and integrates with any agent that can call tools.

**In scope (v1)**: object types, properties, links, actions; projection-style virtual mapping onto an existing PostgreSQL schema; hybrid (exact + semantic) recall over the T-Box; deterministic structured queries over the A-Box; permissioned actions.

**Out of scope (v1)**: see [§14](#14-out-of-scope-v1).

## 2. Core concepts

The authoritative definitions live in [`CONTEXT.md`](../CONTEXT.md). The terms this spec depends on:

| Term | Meaning (abridged) |
|---|---|
| **Ontology** | A domain description split into schema (T-Box) and instances (A-Box). |
| **T-Box** | The schema layer: Object Types, Properties, Links, Actions, declared in YAML and versioned in git. |
| **A-Box** | The instance layer: rows in an existing PostgreSQL database, exposed through the T-Box. |
| **Typed object model** | The metamodel — four primitives: Object Type, Property, Link, Action. |
| **Virtual mapping** | Projection-style binding of a T-Box onto an existing schema; no data is migrated. |
| **Recall** | Discovering relevant T-Box concepts by exact match + semantic similarity. T-Box only. |
| **Structured query** | Deterministic fetch of A-Box instances via a typed query, rewritten to SQL. |
| **Concept card** | The unit returned by recall: one Object Type's compact summary. |
| **Schema drift** | A T-Box mapping no longer matches the physical schema. |
| **T-Box snapshot** | An immutable, content-hash-pinned version of a T-Box. |

## 3. Product form, architecture, and integration

ontology-driven-agent does not host its own agent. It is an agent-agnostic service: the customer's agent is the reasoning brain, and ontology-driven-agent is its reference library and query engine. Integration is **pull-based** — the agent calls Oda's tools to place ontology content into its own context — rather than push-based automatic context injection, because push requires controlling the agent's loop, which is impossible across arbitrary third-party agents.

| Layer | Choice |
|---|---|
| Service | Python + FastAPI |
| Mapping / query rewrite | SQLAlchemy Core (programmatic SQL; owns no schema) |
| Schema validation | Pydantic (T-Box, DSL, tool arguments) |
| T-Box embeddings | pgvector, in the same PostgreSQL instance |
| Agent surface | MCP server (streamable HTTP + stdio) + REST API — both exposing the same 13 tool contracts |
| Embedding model | Pluggable OpenAI-compatible or deterministic hash embedder; vector dimension is probed automatically and stored in pgvector |

**Deployment**: SaaS multi-tenant (`tenant_id → (oda.yaml path, PostgreSQL connection, API key)`) **and** a self-hostable image for customers who will not expose their production database to an external service. Self-hosted installs connect over local stdio or in-network HTTP.

**Reference harness**: a minimal reference agent ships as a demo and integration example — not as a product line. It also validates whether push-style automatic injection deserves a place in v2.

**Authoring support**: `oda inspect-db` profiles a PostgreSQL A-Box source before T-Box authoring. It reports physical schemas, tables/views, columns, keys, FKs, row counts, bounded column profiles, and source-role heuristics. It is intentionally not a T-Box generator: ontology shape must come from domain concepts and use cases, then bind to source data.

## 4. T-Box specification (YAML)

Source of truth, versioned in git. Names: **Object Type = PascalCase; Property / Link / Action = snake_case.**

```yaml
version: 2

domains:                          # optional; powers the opt-in domain index
  order_management: "Receiving and fulfilling orders."
  billing: "Invoicing and payment."

object_types:
  Order:
    description: "A customer's request for goods."   # REQUIRED (embedding + context)
    domain: order_management                         # optional
    aliases: [purchase, sale_order]                  # optional, exact-match recall
    source: orders                                    # REQUIRED: table | view
    key:                                             # REQUIRED in v2: ordered Property references
      parts: [tenant_id, order_number]
    title: order_number                              # REQUIRED in v2: human-readable Property
    properties:
      tenant_id:
        type: uuid
        description: "Tenant that owns the order."
      order_number:
        type: string
        description: "Business order number within a tenant."
      amount:
        type: decimal
        description: "Total order value in base currency."
        aliases: [total, price]
        source: total                                  # column | JSON path | SQL expr; default = name
      status:
        type: enum
        description: "Current fulfillment state."
        values:
          pending: { description: "Accepted but not yet paid." }
          paid: { description: "Payment was accepted." }
          shipped: { description: "Handed to the carrier." }
          cancelled: { description: "Cancelled before fulfillment." }
      meta:
        type: json
        description: "Unmodeled source-system metadata."
        source: metadata
    links:
      customer:
        target: Customer
        cardinality: "N:1"                 # 1:1 | 1:N | N:1 | M:N
        inverse: orders
        description: "Who placed this order."
        source: { via: customer_id }       # FK
      items:
        target: OrderItem
        cardinality: "1:N"
        inverse: order
        description: "Items included in this order."
        source: { via: order_id }
    actions:
      cancel:
        description: "Cancel the order and restock items."   # REQUIRED
        inputs:
          reason: { type: string, required: true }
        outputs:
          new_status: { type: enum, values: [pending, paid, shipped, cancelled] }
        effect: sql                          # sql | http
        idempotent: false                    # meaningful for write actions
        sql:
          write: true
          statement: |
            UPDATE orders SET status = 'cancelled' WHERE id = :id
        # http:                                # alternative to sql
        #   method: POST
        #   url: https://...
        #   auth: { header: Authorization, from: tenant }
```

### Field reference

**Object Type**: `description` (required), `domain`, `aliases`, `source` (required), `key`, `title`, `properties`, `links`, `actions`. In v2, `key.parts` is a non-empty ordered list of local Property names, and `title` is a local Property name. The v1 scalar `key: column_name` remains accepted only for compatibility.

**Property**: `type` (required), `source`, `description` (required), `aliases`, `values` (when `type: enum`). In v2, enum `values` is a mapping from literal to `{description, aliases?}`; the v1 list syntax remains accepted for compatibility.

**Link**: `target` (required), `cardinality` (required), `source` (required), `inverse`, `description`, `aliases`. A direct composite Link uses `source.pairs`, an ordered list of `{source_property, target_property}` pairs. An M:N composite Link uses equally sized `left` and `right` join-column lists, ordered to the source and target key parts.

**Action**: `description` (required), `inputs`, `outputs`, `effect` (required), `idempotent`, plus exactly one of `sql` (`write`, `statement` or `procedure`) or `http` (`method`, `url`, `auth`).

### Scalar types

`string | int | float | decimal | boolean | date | datetime | time | uuid | enum | json`

### Two rules

1. `description` is mandatory on every Object Type, Property, Link, and Action — it is the raw material for embedding and for in-context reasoning.
2. A mapping too involved for the declarative forms must point at a SQL **view**, not a monster expression in YAML.

## 5. Mapping model (projection, not identity)

A business concept is not assumed to equal a table. Every mapping is a projection of how to materialize that concept from the physical schema.

| Element | `source` forms |
|---|---|
| Object Type | table name · view name |
| Property | column name · JSON path (`meta.tier`) · SQL expression (`SUM(orders.total)`) |
| Link | foreign key `{via: col}` · join table · property pairs · join condition |

Simple cases degrade to syntax sugar (`source: <table>`, `source: <column>`, `source: {via: <fk>}`). The escape hatch is a customer-maintained SQL view. Rationale: [`0004-projection-mapping.md`](./adr/0004-projection-mapping.md).

### Identity and relationship mappings in v2

`key.parts` is semantic identity, not a list of physical columns: every part names a local Property, whose own `source` decides how it reaches PostgreSQL. A composite direct relationship therefore makes its business equality explicit:

```yaml
links:
  customer:
    target: Customer
    cardinality: "N:1"
    description: "Customer that placed this order."
    source:
      pairs:
        - { source_property: tenant_id, target_property: tenant_id }
        - { source_property: customer_number, target_property: customer_number }
```

Each pair must reference declared Properties with the same scalar type. This is the generic alternative to relationship attributes: model a relationship that needs attributes as its own Object Type and link to it.

## 6. Query DSL

`query_ontology` takes a JSON query over the typed object model; the service validates it against the T-Box and rewrites it to SQL.

```json
{
  "select": "Order",
  "where": {
    "customer.id": "c_123",
    "status": ["paid", "shipped"]
  },
  "traverse": [
    { "link": "customer", "project": ["name"] }
  ],
  "project": ["amount", "status"],
  "order_by": [{ "property": "amount", "direction": "desc" }],
  "limit": 20
}
```

- `select`: Object Type name (required).
- `where`: filters keyed by property path (`link.property` supported). A scalar means equality; a list means `IN`; `{"$eq"|"$ne"|"$gt"|"$lt"|"$gte"|"$lte"|"$in"|"$contains": v}` expresses operators.
- `traverse`: inline linked objects, each `{link, project?, select?}`. 1:1/N:1
  links are inlined as a single nested object; 1:N/M:N links are executed as
  a follow-up query (N+1) and returned as a list under the link name. The
  LIMIT applies to base objects, and each item carries its full linked list.
- `project`: properties to return. Default: key + all scalar properties.
- `order_by`, `limit` (≤ guardrail), `offset`.

Results are returned under T-Box names only — no physical column names leak.

### Aggregation

Analytical queries use `group_by` + `aggregate` (a `project`/`traverse` are
forbidden in this mode; `where` filters rows before grouping, `having`
filters groups after).

```json
{
  "select": "Invoice",
  "group_by": ["customer.country"],
  "aggregate": [
    { "function": "sum", "property": "total" },
    { "function": "count" }
  ],
  "having": { "sum_total": { "$gt": 100 } },
  "order_by": [{ "property": "sum_total", "direction": "desc" }],
  "limit": 10
}
```

- `group_by`: dotted property paths (`link.property`); the path itself is
  the output key (e.g. `customer.country`).
- `aggregate`: `{function: sum|avg|count|min|max|median, property?, distinct?, alias?}`.
  `sum`/`avg`/`median` require a numeric property (`median` compiles to
  `percentile_cont(0.5) WITHIN GROUP (ORDER BY ...)`); `count` may omit
  `property` (`COUNT(*)`); `distinct: true` emits `COUNT(DISTINCT property)`
  (requires a property); aliases default to `{function}_{property}` with dots
  flattened to underscores (or `count`).
- `top_n`: `{partition_by: [group keys], order_by: [aliases|group keys],
  per_group: n}` — keeps the top-n rows per partition group via
  `ROW_NUMBER()` over the aggregated result. The overall `limit` still caps
  the total rows returned (page with the cursor for more).
- `having`: same operator syntax as `where`, keyed by aggregate aliases.
- `order_by` may reference group keys or aggregate aliases.
- Results are flat rows: `{"customer.country": "USA", "sum_total": 523.06}`
  (no nesting), with the same pagination/truncation semantics.

## 7. Tool contract

Thirteen tools, exposed identically over MCP (streamable HTTP and stdio) and REST.
`expand` also returns `incoming_links` (reverse edges) and `row_count`.

| Tool | Purpose | Returns |
|---|---|---|
| `recall_ontology` | Hybrid discovery of relevant concepts | `{cards: ConceptCard[]}` |
| `expand` | Full definition of a concept | full Object Type definition |
| `query_ontology` | Deterministic A-Box fetch (optional `digest` summary) | `{items, truncated, next_cursor?, digest?}` |
| `invoke_action` | Permissioned execution | result or approval request |
| `ontology_domains` | Opt-in domain index | `{domains: [{name, description}]}` |
| `relate` | Shortest T-Box link chains between two concepts (with per-hop instance counts) | `{paths: [{concepts, hops, summary}]}` |
| `property_lookup` | Find object types that declare a named property | `{matches: [...]}` |
| `list_concepts` | List object types, optionally constrained to one domain | `{concepts: [...]}` |
| `column_stats` | Compute row/null/distinct/range statistics for a property | `{stats: ...}` |
| `property_values` | Distinct values of a property (with counts), or all scalar properties when omitted | `{values: [{value, count}]}` or `{properties: {…}}` |
| `sample` | A few real instances (default projection) for a low-token peek at data shape | `{items: [...]}` |
| `plan_query` | Compile an intent (+ optional anchors) into 1-3 validated candidate DSLs | `{candidates: [{dsl, rationale, confidence}]}` or `{cannot_plan: …}` |
| `verify` | Re-run a query and check asserted claims against the result | `{claims: [{verdict, claimed, actual, diff?}], all_true}` |

**ConceptCard** (recall unit): `{name, domain?, description, properties: {name→type}, links: {name→{target, cardinality}}, actions: {name→summary}, score}`.

`ontology_domains` is currently always available. There is **no automatic T-Box injection** at session start; recall is the sole discovery primitive. Rationale: [`0007-recall-is-the-only-discovery-primitive.md`](./adr/0007-recall-is-the-only-discovery-primitive.md).

## 8. Error contract

Every tool returns a structured envelope.

- Success: `{ "ok": true, "data": <tool result> }` (plus tool-specific fields like `truncated`, `next_cursor`).
- Failure: `{ "ok": false, "error": { "code", "message", "hint", "details" } }`.

Error codes (machine-readable):

| code | meaning |
|---|---|
| `validation_error` | invalid YAML, DSL, or arguments |
| `unknown_concept` | unknown Object Type / Property / Link / Action |
| `schema_drift` | mapping no longer matches the physical schema |
| `permission_denied` | tenant or action not authorized |
| `rate_limited` | request or concurrency admission limit exceeded |
| `action_needs_approval` | write action awaiting approval |
| `query_too_expensive` | exceeds guardrails without truncation |
| `not_found` | instance not found |
| `db_error` | database failure (sanitized — never leaks SQL, schema, or connection strings) |
| `http_error` | HTTP action transport failure or non-2xx response |
| `timeout` | query or action timed out (statement_timeout, SQLSTATE 57014) |
| `internal_error` | unexpected failure (added by implementation; see §0) |

`hint` always tells the agent how to fix or route around the problem. `schema_drift` is surfaced automatically when a query hits a missing table/column (SQLSTATE 42P01/42703), and `timeout` when a statement is cancelled (57014).

## 9. Runtime defaults and guardrails

| Setting | Default |
|---|---|
| Recall threshold (semantic) | 0.4 |
| Recall token budget | 2000 |
| Recall hard cap | 16 cards |
| Exact-match priority | always — `name` + `aliases` matches rank above semantic score |
| Query max rows | 100 |
| Query traverse depth | ≤ 4 |
| Query statement timeout | 5 s |

Over-limit queries return `{truncated: true, next_cursor}` rather than failing silently.

## 10. Actions and safety

- Read-only SQL actions execute directly.
- Write SQL actions are denied by default; they require per-action approval or tenant pre-authorization (`action_needs_approval`).
- HTTP actions have a separate per-tenant switch (they reach outside the mapped database).
- Non-idempotent actions return an `idempotency_key`; retries deduplicate on it.
- SQL actions run in a transaction that rolls back on failure. HTTP actions cannot roll back; they report a committed/unknown outcome.
- Every action is audited (write actions mandatory): who, tenant, action, parameter hash, result, timestamp.

Rationale: [`0006-action-safety.md`](./adr/0006-action-safety.md).

## 11. Versioning and upgrades

- A T-Box snapshot is identified by its content hash (sha256).
- Runtime services bind to the loaded T-Box snapshot until restarted or recreated.
- Snapshot garbage collection is age-based in v1 (`oda snapshots gc`); service-side session-pinning and explicit tenant upgrade workflows are outside the v1 service boundary per ADR-0009.
- No file-watch hot reload in production; development iterates by restart.
- Mapping drift is checked at load (`information_schema`) as warnings; at query time it surfaces as `schema_drift`, never a silent empty result.

Rationale: [`0005-versioned-tbox-snapshots.md`](./adr/0005-versioned-tbox-snapshots.md).

## 12. Multi-tenancy

One service can host many tenants; each tenant is isolated by API key and maps to its own T-Box path, PostgreSQL connection, and write policy (`ODA_TENANTS=tenants.yaml`). Single-tenant mode remains the default for local development.

## 13. Observability, audit, and recall evaluation

- **Observability**: structured JSON logs + OpenTelemetry traces + per-tool metrics (latency, recall hit-rate, query count, error rate, token usage).
- **Audit**: append-only audit log for all actions; writes mandatory.
- **Recall evaluation**: offline golden set (query → expected concept IDs) run in CI on every T-Box change, reporting precision@k / recall@k; plus online feedback (thumbs up/down) fed back into `aliases` and embeddings.

## 14. Out of scope (v1)

- Inheritance / subtyping
- RDF / OWL / SPARQL / DL reasoning / LPG graph database (see [`0003-no-rdf-graphdb-inference.md`](./adr/0003-no-rdf-graphdb-inference.md))
- Semantic retrieval over A-Box instance data (see [`0002-tbox-recall-abox-query.md`](./adr/0002-tbox-recall-abox-query.md))
- Modeling UI and LLM-assisted modeling
- Bundled monitoring stack. Oda exports metrics/traces and ships dashboard/alert assets, but does not run Prometheus, Grafana, or notification routing itself.

## 15. Decision log

| ADR | Decision |
|---|---|
| [0001](./adr/0001-virtual-mapping.md) | Virtual mapping over a platform-managed store |
| [0002](./adr/0002-tbox-recall-abox-query.md) | Recall targets the T-Box; the A-Box is queried deterministically |
| [0003](./adr/0003-no-rdf-graphdb-inference.md) | No RDF triple store, GraphDB, SPARQL, or OWL inference |
| [0004](./adr/0004-projection-mapping.md) | Projection-style mapping, not 1:1 |
| [0005](./adr/0005-versioned-tbox-snapshots.md) | T-Box snapshots are versioned; GC is age-based in v1 |
| [0006](./adr/0006-action-safety.md) | Write actions require approval; reads execute directly |
| [0007](./adr/0007-recall-is-the-only-discovery-primitive.md) | Recall is the only discovery primitive |
