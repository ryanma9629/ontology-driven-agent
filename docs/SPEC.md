# ontology-driven-agent — Specification

Status: accepted (grilling session consensus). Companion to the glossary in [`../CONTEXT.md`](../CONTEXT.md) and the decision log in [`./adr/`](./adr/).

## 0. Implementation status and deviations

Implemented (see [`../README.md`](../README.md) for the current CLI surface):

- T-Box loader/validator (`oda validate`, `oda validate --strict`) — §4
- T-Box-grounded Modeled SQL validated with SQLGlot and rewritten to PostgreSQL
  CTEs with bounded execution — §6, §9
- Hybrid recall over pgvector (`oda.context.recall`), pluggable embedder (`openai`/`hash`) — §7, §11
- REST + MCP transports with 9 agent-facing tools and the §8 envelope — §7, §8
- T-Box/A-Box retrieval: `find_entity_paths` (path search), `find_properties` (field ownership),
  `list_ontology_entities` (domain and ontology browsing), `inspect_abox` (samples, value domains, and data-shape statistics),
  `query_abox.digest` (result summary) — §7
- Modeled SQL: explicit joins, `EXISTS`, aggregation, subqueries, CTEs, and
  window functions within a read-only semantic profile — §6
- Multi-tenancy with API-key auth (`ODA_TENANTS`) — §12
- Durable PostgreSQL Action invocations, frozen approval binding, owner-scoped idempotency and atomic success receipts — §10, §13
- Snapshot registry + GC (`oda index`, `oda snapshots`) — §11, ADR-0005
- Schema-drift checks (`oda drift-check`) and query-time `schema_drift` mapping — §9, ADR-0005
- Statement timeout (default 5000 ms) with `timeout` error mapping — §9
- Per-tool metrics (`GET /metrics`, Prometheus text) + structured JSON request logs — §13
- OpenTelemetry traces (`ODA_OTEL_ENDPOINT`; tool/service/HTTP spans) — §13
- Recall feedback endpoint (`POST /feedback/recall`) for semantic-quality signals — §13
- Reference pull-based demo agent (`oda demo`, OpenAI-compatible chat) with
  Web UI by default and `--cli` for line REPL sessions — §3, F1-B
- Answer-level attribution (`query_abox.include_refs`: per-row `row_key` +
  query `fingerprint` + `schema_ver`, query-level for aggregations) — §7
- Static query preflight (`query_abox(mode="validate")`), snapshot-version
  preconditions, typed output metadata, and stateless repair requirements — §6, §8
- Interactive quality in the demo agent: `[clarify]` turns (the agent asks a
  concise question instead of guessing when intent is ambiguous; the user's
  answer continues the task; capped at two per conversation) and an automatic
  user-facing grounding section (concepts → query → cited rows) — §3
- Parallel tool execution in the demo agent: multiple independent tool calls
  in one message round run concurrently (bounded at 4 workers), with results
  attached in the original call order; service init paths and metrics are
  lock-guarded for thread safety — §3
- HTTP Action definitions use a durable provider with deployment-registered
  adapters; uncertain writes are never automatically retried — §10, §14
- Action preparation: `invoke_action(mode="preview")` performs read-only
  inspection and persists a frozen invocation without running business writes.
  Execute/status modes share its durable identity for both SQL and HTTP Actions — §10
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
- **HTTP provider is adapter-gated** — a fixed T-Box HTTP binding dispatches
  only through a deployment-registered adapter. Missing adapters fail closed;
  uncertain mutations remain `unknown` and are never automatically retried.
- **Flat Modeled SQL results only** — relationship navigation uses explicit
  canonical joins or correlated subqueries; nested traversal response shaping
  is not part of the read profile.
- **Filtering by the instance key is always allowed** even when the key is not a declared property.
- **Exact-match vocabulary is `name` + `aliases` only** — property/link/action names participate semantically, never as exact hits (prevents a query word that coincides with a link name from hijacking the top slot).
- **Domain browsing is folded into `list_ontology_entities(include_domains=true)`**.
- **MCP auth** — stdio trusts the local process; streamable-HTTP MCP inherits the REST API key when mounted, otherwise runs per-tenant.
- **Snapshot GC is age-based** — service-side session-pinning is out of scope per ADR-0009.
- **Relational backend first** — A-Box query execution currently ships only the
  relational backend, validated against PostgreSQL through SQLAlchemy. Graph
  and document backend packages are placeholders for future adapter work.

## 1. Purpose and scope

ontology-driven-agent is a **general-purpose, ontology-driven agent** product. It lets an agent query a project's ontology at runtime and inject the relevant schema and data into its context, so the agent can write reports, make decisions, and call tools grounded in a shared domain model.

It is **not** a standalone natural-language-to-physical-SQL product. The ontology is the agent's *world model*, not a thin BI semantic layer. An agent grounds its question in the T-Box before it writes Modeled SQL; Oda remains agent-agnostic and hosts no agent of its own.

**In scope (v1)**: object types, properties, links, actions, and experimental Rules; projection-style virtual mapping onto an existing PostgreSQL schema; hybrid (exact + semantic) recall over the T-Box; deterministic read-only Modeled SQL over the A-Box; permissioned actions.

**Out of scope (v1)**: see [§14](#14-out-of-scope-v1).

## 2. Core concepts

The authoritative definitions live in [`CONTEXT.md`](../CONTEXT.md). The terms this spec depends on:

| Term | Meaning (abridged) |
|---|---|
| **Ontology** | A domain description split into schema (T-Box) and instances (A-Box). |
| **T-Box** | The schema layer: Object Types, Properties, Links, Actions, and Rules, declared in YAML and versioned in git. |
| **A-Box** | The instance layer: rows in an existing PostgreSQL database, exposed through the T-Box. |
| **Typed object model** | The metamodel — five primitives: Object Type, Property, Link, Action, Rule. |
| **Virtual mapping** | Projection-style binding of a T-Box onto an existing schema; no data is migrated. |
| **Recall** | Discovering relevant T-Box concepts by exact match + semantic similarity. T-Box only. |
| **Modeled SQL** | Deterministic read-only SQL over T-Box Models and public Properties, rewritten to PostgreSQL. |
| **Concept card** | The unit returned by recall: one Object Type or Rule's compact summary. |
| **Schema drift** | A T-Box mapping no longer matches the physical schema. |
| **T-Box snapshot** | An immutable, content-hash-pinned version of a T-Box. |

## 3. Product form, architecture, and integration

ontology-driven-agent does not host its own agent. It is an agent-agnostic service: the customer's agent is the reasoning brain, and ontology-driven-agent is its reference library and query engine. Integration is **pull-based** — the agent calls Oda's tools to place ontology content into its own context — rather than push-based automatic context injection, because push requires controlling the agent's loop, which is impossible across arbitrary third-party agents.

| Layer | Choice |
|---|---|
| Service | Python + FastAPI |
| Mapping / query rewrite | SQLGlot AST validation/rewrite + SQLAlchemy bound execution (owns no schema) |
| Schema validation | Pydantic (T-Box and tool arguments) |
| T-Box embeddings | pgvector, in the same PostgreSQL instance |
| Agent surface | MCP server (streamable HTTP + stdio) + REST API — both exposing the same 9 tool contracts |
| Embedding model | Pluggable OpenAI-compatible or deterministic hash embedder; vector dimension is probed automatically and stored in pgvector |

**Deployment**: SaaS multi-tenant (`tenant_id → (oda.yaml path, PostgreSQL connection, API key)`) **and** a self-hostable image for customers who will not expose their production database to an external service. Self-hosted installs connect over local stdio or in-network HTTP.

**Reference harness**: a minimal reference agent ships as a demo and integration example — not as a product line. It also validates whether push-style automatic injection deserves a place in v2.

## 4. T-Box specification (YAML)

Source of truth, versioned in git. Names: **Object Type = PascalCase; Property / Link / Action = snake_case.**

```yaml
version: 4

domains:                          # optional; powers the opt-in domain index
  order_management: "Receiving and fulfilling orders."
  billing: "Invoicing and payment."

object_types:
  Order:
    description: "A customer's request for goods."   # REQUIRED (embedding + context)
    domain: order_management                         # optional
    aliases: [purchase, sale_order]                  # optional, exact-match recall
    source: orders                                    # REQUIRED: table | view
    key:                                             # REQUIRED in v4: ordered Property references
      parts: [tenant_id, order_number]
    title: order_number                              # REQUIRED in v4: human-readable Property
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
      customer_key:
        type: uuid
        source: customer_id
        visibility: internal
        description: "Internal binding key for the customer."
    links:
      customer:
        target: Customer
        description: "Who placed this order."
        multiplicity:
          targets_per_source: zero_or_one
          sources_per_target: zero_or_many
        inverse:
          name: orders
          description: "Orders placed by this customer."
        binding:
          direct:
            pairs:
              - source_property: customer_key
                target_property: customer_id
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

**Object Type**: `description` (required), `domain`, `aliases`, `source` (required), `key`, `title`, `properties`, `links`, `actions`. In v4, `key.parts` is a non-empty ordered list of local Property names, and `title` is a local Property name. The v1 scalar `key: column_name` remains accepted only for compatibility.

**Property**: `type` (required), `source`, `description` (required), `visibility` (`public` by default), `aliases`, `values` (when `type: enum`). Internal Properties may be keys or typed direct-Link bindings but are never recalled or projectable in Modeled SQL.

**Link (v4)**: `target` (required), `description`, `aliases`, two-sided `multiplicity`, object-form `inverse`, and one `binding`. A direct binding has ordered typed `{source_property, target_property}` pairs. A pure M:N binding has `through.join_table`, `source_columns`, and `target_columns`, ordered to the source and target keys. The inverse navigation is generated; do not declare a reciprocal Link. Versions 1–3 remain loadable only through catalog normalization.

**Action**: `description` (required), `inputs`, `outputs`, `effect` (required), `idempotent`, plus exactly one of `sql` (`write`, `statement` or `procedure`) or `http` (`method`, `url`, `auth`, `headers`, `body_template`, `timeout`, `write`). HTTP adapters are deployment-owned and selected only by exact Action ID.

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
| Link (v4) | typed direct Property pairs · pure-association `through` binding |

Simple cases use `source: <table>` and `source: <column>` syntax. A mapping too involved for typed pairs or a pure association must be a customer-maintained SQL view. Raw Link conditions are not part of v4. Rationale: [`0004-projection-mapping.md`](./adr/0004-projection-mapping.md).

### Identity and relationship mappings in v4

`key.parts` is semantic identity, not a list of physical columns: every part names a local Property, whose own `source` decides how it reaches PostgreSQL. A canonical direct relationship declares its business equality once:

```yaml
links:
  customer:
    target: Customer
    description: "Customer that placed this order."
    multiplicity: {targets_per_source: exactly_one, sources_per_target: zero_or_many}
    inverse: {name: orders, description: "Orders placed by this customer."}
    binding:
      direct:
        pairs:
          - { source_property: tenant_id, target_property: tenant_id }
          - { source_property: customer_number, target_property: customer_number }
```

Each pair must reference declared Properties with the same scalar type. This is the generic alternative to relationship attributes: model a relationship that needs attributes as its own Object Type and link to it.

## 6. Modeled SQL

`query_abox` accepts one read-only Modeled SQL statement and a separate named
parameter map. A snapshot-pinned T-Box compiles to Semantic Models and
canonical Link templates; SQLGlot parses and validates the SQL profile before
Oda renders PostgreSQL CTEs and executes bound parameters.

```json
{
  "sql": "SELECT i.invoice_id AS invoice_id, c.country AS country FROM Invoice AS i JOIN Customer AS c ON i.customer = c WHERE i.invoice_date >= :from_date ORDER BY i.invoice_id LIMIT 20",
  "parameters": {"from_date": "2026-01-01"},
  "include_refs": true
}
```

Input uses T-Box Model and public Property names, not physical tables or
columns. Every projection has an explicit alias and every column reference is
qualified. Parameters are named and supplied separately. The profile permits a
single `SELECT` or `UNION`, non-recursive CTEs, nested subqueries, explicit
joins, correlated `EXISTS`, standard scalar/aggregate/window functions,
`CASE`, casts, ordering, and bounded `LIMIT`/`OFFSET`.

`query_abox` defaults to `mode="execute"`. Its optional
`mode="validate"` takes the same parser, semantic validator, and physical
compiler path without opening a database connection; it returns `valid`,
`schema_ver`, typed output columns, and `effective_limit`, but no rows or
physical SQL. Validation is not evidence that a mapping is current, a database
is available, or a query answers the intended question. Discovery and
inspection return the active `schema_ver`; an Agent may supply it as
`expected_schema_ver` on either mode to reject a query before compilation when
the active ontology has changed. This is a semantic T-Box precondition, not a
data snapshot or server-side session.

It rejects `SELECT *`, DML, DDL, commands, external sources, table-valued
functions, multiple statements, physical identifiers, unqualified columns,
internal Properties, and noncanonical join predicates. Internal `__oda_*` keys
never appear in caller SQL: Model-to-Model navigation names a declared Link as
`source.link = target_alias`, which Oda compiles privately. A **Derived Relation** is the typed,
explicitly labelled result of a CTE or subquery, not an Object Type or Link;
two Derived Relations may use a constrained compatible-output-column equality
join for analytical comparison without creating or inferring a business Link.

Expression validation is fail-closed. Numeric `int`/`float`/`decimal` values
may widen together and `string`/`enum` form the text family; any other
cross-type comparison or branch requires an explicit portable `CAST`.
Portable temporal bucketing uses `EXTRACT(YEAR|MONTH|DAY FROM date_or_timestamp)`
and `EXTRACT(HOUR|MINUTE|SECOND FROM time_or_timestamp)`; it returns an integer
and rejects dialect-specific fields such as `EPOCH`.
Portable casts are limited to a scalar compatibility matrix: numeric values
may cast among numeric types or to text; text may cast to the documented
scalar families; enums may cast to text; temporal values may cast only within
their compatible temporal family or to text; UUIDs may cast to UUID or text;
and JSON is never castable. In particular, date, time, and timestamp values
cannot be cast to numeric types.

Aggregates are legal only in `SELECT`, `HAVING`, and `ORDER BY`; windows must
use an explicit `OVER` and are legal only in `SELECT` and `ORDER BY`. Nested
aggregate/window evaluation is rejected, as are aggregate/window expressions
in `WHERE`, `JOIN ... ON`, or `GROUP BY`. `HAVING` requires either `GROUP BY`
or a non-window aggregate. Aggregates and scalar functions validate their
input families, CTE and UNION outputs retain compatible semantic types, and
every non-aggregate expression in an aggregate query must satisfy the portable
`GROUP BY` rule.

The outer `FROM` Model establishes root grain. Aggregating a root measure after
a to-many Link join is rejected unless the query protects its grain with a
pre-aggregation CTE or a semantically valid `DISTINCT`; child measures and
child counts remain valid. Results are flat objects keyed by the explicit SQL
aliases. The first physical target is PostgreSQL; the input profile is
ANSI-like portable syntax, not a multi-database execution promise.

## 7. Tool contract

Nine tools, exposed identically over MCP (streamable HTTP and stdio) and REST.
`find_ontology_entities` and `get_ontology_entity` return the active
`schema_ver`. `get_ontology_entity` also returns `incoming_links` (reverse edges), `row_count`, and a
T-Box-derived `query_context` with public Modeled SQL `FROM` / `JOIN` skeletons. The
context is generated for the active snapshot and never contains physical mappings.
Each v4 incoming edge carries its role direction and both multiplicity
dimensions; generated inverse navigations are ordinary reverse edges.

| Tool | Purpose | Returns |
|---|---|---|
| `find_ontology_entities` | Hybrid discovery of relevant concepts | `{cards: ConceptCard[], exact_matches, schema_ver}` |
| `get_modeled_sql_recipe` | Supported query-shape template grounded in a root Model | `{recipe, query_context, path_context?, template, guidance, evidence_requirements, stages?}`; `segmented_aggregate` returns bounded ordered stages |
| `get_ontology_entity` | Full definition of a concept | Object Type or Rule definition plus `schema_ver` |
| `query_abox` | Validated read-only Modeled SQL execution or static preflight | execute: `{items, truncated, metadata, digest?, ref?}`; validate: `{mode, valid, validation_scope, schema_ver, columns, effective_limit}` |
| `invoke_action` | Permissioned execution | result or approval request |
| `find_entity_paths` | Shortest T-Box link chains between two concepts (with per-hop instance counts) | `{paths: [{concepts, hops, summary, query_context}]}` |
| `find_properties` | Find object types that declare a named property | `{matches: [...]}` |
| `list_ontology_entities` | List domains, object types, or Rules [experimental] | `{domains?: [...], concepts: [...]}` |
| `inspect_abox` | A-Box inspection with `mode=sample|stats|values` | `{items: [...]}`, property statistics, or `{values: [...]}` / `{properties: ...}` |

**ConceptCard** (recall unit): `{name, domain?, description, properties: {name→type}, links: {name→{target, multiplicity}}, actions: {name→summary}, score}`.
For a v4 Link, `multiplicity` contains `targets_per_source` and
`sources_per_target`; the legacy `cardinality` field appears only while an
accepted v1–v3 T-Box is being normalized.

There is **no automatic T-Box injection** at session start; recall is the sole discovery primitive. Rationale: [`0007-recall-is-the-only-discovery-primitive.md`](./adr/0007-recall-is-the-only-discovery-primitive.md).

## 8. Error contract

Every tool returns a structured envelope.

- Success: `{ "ok": true, "data": <tool result> }`.
- Failure: `{ "ok": false, "error": { "code", "message", "hint?", "details?", "repair?" } }`.
  For parseable Modeled SQL with multiple independent mechanical authoring defects, `details`
  retains the primary `repair_class` and may add a public-safe `diagnostics` list. Diagnostics
  are advisory only: they never relax validation, infer semantic names, or expose physical mappings.
  Recognized repair classes also include stateless `repair` requirements:
  `{class, max_equivalent_retries, next_step}`. The external Agent owns attempt
  counters and circuit state; Oda never stores conversational retry history.

Error codes (machine-readable):

| code | meaning |
|---|---|
| `validation_error` | invalid YAML, Modeled SQL, or arguments |
| `unknown_concept` | unknown Object Type / Property / Link / Action |
| `schema_drift` | mapping no longer matches the physical schema |
| `schema_version_mismatch` | caller's expected T-Box snapshot is no longer active |
| `permission_denied` | tenant or action not authorized |
| `rate_limited` | request or concurrency admission limit exceeded |
| `action_configuration_error` | unavailable provider, inspection, or Action metadata configuration |
| `action_outcome_unknown` | outcome cannot yet be established; retain invocation ID and do not redispatch |
| `query_too_expensive` | exceeds guardrails without truncation |
| `not_found` | instance not found |
| `db_error` | database failure (sanitized — never leaks SQL, schema, or connection strings) |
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
| Query max offset | 10,000 |
| Query max response bytes | 1 MiB |
| Query statement timeout | 5 s |

An explicit SQL limit above the configured budget is rejected; a response
trimmed by row or byte budgets returns `{truncated: true}`. Execute-mode
metadata reports `effective_limit` and `truncation_reasons`
(`row_limit` / `response_bytes`), even for an empty result. Initial Modeled SQL
has no opaque cursor.

## 10. Actions and safety

- One public tool requires `mode=preview|execute|status`; no actor, approval flag, legacy numeric approval ID, or `dry_run` is accepted.
- Every mode requires an exact Action grant. Writes also require a trusted administrative decision or named preauthorization; the blanket bypass is retired. A pending review is a normal invocation result with `status=pending_approval`, not a request error.
- New writes require a caller-supplied idempotency key from their first preview/execute. Tenant/principal/key identify one immutable intent, including its frozen validation contract. Completed receipts remain replayable after the Action definition changes.
- Preview never performs business writes. Approval never executes. The owner continues a ready invocation explicitly by ID. Status is a pure ledger projection with no provider I/O or state update, including when an invocation has expired.
- SQL dispatch rechecks current authority, versions, expiry and relevant state. Business mutation, validated receipt and success event commit atomically. Concurrency is protected by durable claims, attempt tokens and row locks, not Agent memory.
- `ok=true` means the tool request was handled; only `data.status=succeeded` reports successful completion. Running/unknown outcomes must not trigger automatic mutation retries. Errors and traces exclude private bindings and inspection state.
- HTTP dispatch uses a deployment-registered adapter selected by exact Action
  ID. It bounds time and captured output, redacts private binding data, requires
  an explicit idempotency-header contract for writes, and never retries an
  uncertain mutation. Accepted asynchronous work is reconciled only through a
  trusted operational path.

Current scope and remaining release work: [Action implementation status](ACTION_IMPLEMENTATION_STATUS.md).
The historical rationale in [ADR-0006](./adr/0006-action-safety.md) predates this durable lifecycle.

## 11. Versioning and upgrades

- A T-Box snapshot is identified by its content hash (sha256).
- Runtime services bind to the loaded T-Box snapshot until restarted or recreated.
- Discovery and inspection expose the active hash as `schema_ver`; a request may
  require it with `expected_schema_ver`. A mismatch does not select an older
  snapshot: it asks the Agent to re-ground against the active ontology.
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
| [0012](./adr/0012-multi-abox-backend-boundary.md) | Separate A-Box physical backends from Modeled SQL semantics |
