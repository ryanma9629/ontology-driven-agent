# Modeled SQL Query Surface Design

## Goal

Replace Oda's custom read-only A-Box Query DSL with a constrained Modeled SQL
surface that an agent can write after T-Box grounding.  Preserve Oda's ontology
semantics, virtual mapping, read safety, budgets, data exploration, and answer
attribution without adding a second semantic query language or a persistent
semantic-query IR.

## Scope

This design changes read-only A-Box querying, analytical planning, Link
authoring, and their MCP/REST/tool contracts.  It retains T-Box recall,
`find_entity_paths`, `get_ontology_entity`, `inspect_abox`, Actions, tenancy,
tracing, and the PostgreSQL-backed virtual mapping.

The first delivery supports object retrieval, typed filtering, explicit joins,
existence subqueries, aggregation, CTEs, nested subqueries, `CASE`, standard
window functions, ordering, and limits.  It targets PostgreSQL physically.
The modeled input profile intentionally excludes writes, DDL, physical table
or column names, database-specific functions, recursive CTEs, cursor paging,
and arbitrary SQL text embedded in T-Box Links.

## Context

The current Query DSL is safe and deterministic, but each new analytical need
becomes a new Pydantic shape, compiler branch, tool example, planner hint, and
error rule.  It also makes the LLM learn Oda-specific syntax before it can use
ordinary relational ideas such as a subquery or a CTE.

Current Links mix a semantic navigation role with a physical binding.  Both
directions are declared independently, while `via` changes physical meaning
according to cardinality.  This duplicates mappings and makes the source of a
relationship less explicit.  The replacement must make relationships easier to
author and safer to compile, not merely exchange one syntax for another.

## Decision summary

```text
natural-language question
        │
        ▼
T-Box recall, expansion, path discovery, and safe data exploration
        │
        ▼
Modeled SQL + named parameters
        │  SQLGlot parse, AST policy, catalog and Link validation
        ▼
generated semantic CTEs + rewritten physical SQL
        │  PostgreSQL dialect rendering and parameter binding
        ▼
read-only A-Box result with attribution
```

The semantic catalog in this diagram is a deterministic, in-memory compilation
of a pinned T-Box snapshot.  It is not an Agent-authored format, an API
payload, or a second source of truth.

## Modeled SQL profile

Modeled SQL is ordinary SQL with a deliberately small read profile.  Model and
Property names are T-Box names; physical names never appear in an Agent query.
Named `:parameters` are the service binding convention and are passed in a
separate JSON object.

```sql
SELECT
  c.country,
  COUNT(DISTINCT i.invoice_id) AS invoice_count,
  SUM(i.total) AS revenue
FROM Invoice AS i
JOIN Customer AS c
  ON i.__oda_customer_key = c.__oda_key
WHERE i.invoice_date >= :from_date
GROUP BY c.country
ORDER BY revenue DESC
LIMIT 20
```

`__oda_*` columns are generated internal semantic keys.  They exist only in
the generated model CTEs, cannot be projected, filtered, grouped, or ordered,
and may appear only in the canonical Link join fragment that the catalog gives
the agent.  Thus the query is valid SQL without exposing the physical FK
column.  A relationship bridge for an M:N Link is also a generated CTE and is
used only through its catalog-provided join fragment.

The profile permits one `SELECT`/`UNION` statement with non-recursive CTEs and
nested subqueries.  It permits column references, literals, named parameters,
Boolean predicates, `CASE`, casts, standard scalar functions, standard
aggregates, and window functions.  It forbids `SELECT *`, unqualified column
references, physical identifiers, `INSERT`, `UPDATE`, `DELETE`, `MERGE`, DDL,
commands, external tables, table-valued functions, and multiple statements.

This is an ANSI-like portability profile, not a claim that a universal
executable ANSI dialect exists.  SQLGlot's default dialect is a broad
superset; Oda must enforce its own AST allowlist, then render with the explicit
physical target dialect.  SQLGlot itself is intentionally a parser and
transpiler rather than a complete semantic validator, so Oda owns catalog,
type, policy, and relationship validation.  See the
[SQLGlot documentation](https://sqlglot.com/sqlglot.html).

## Semantic catalog

`compile_semantic_catalog(tbox, snapshot_hash)` produces immutable Model and
Link metadata for one T-Box snapshot:

- A Model has an Object Type name, semantic projection columns, typed key,
  title, hidden Link-key columns, source mapping, and row-security predicate.
- A Navigation has a source Model, role name, target Model, aliases,
  description, multiplicity, and an explicit object-form inverse role. Its
  inverse name is deterministic authoring metadata, not optional inference.
- A RelationshipBinding consists of either ordered typed Property equality
  pairs or an ordered pure-association `through` mapping.
- A generated SQL fragment identifies the exact CTE aliases and equality
  predicates required to use each Navigation.

The catalog is recomputed for each T-Box snapshot and is exposed to Agents only
through compact concept cards and full concept expansion.  Concept expansion
adds model columns, hidden-key join templates, allowed functions, and relation
metadata.  It never exposes a physical source, raw source expression,
connection string, or generated physical SQL.

## Canonical Link design

T-Box v4 changes a Link from two independently mapped directed edges to one
declared relationship with two navigation roles. The declaration belongs to
one Object Type and must include an explicit object-form inverse; the inverse
name is deterministic and generated on the target, never declared a second
time. It is not optional.

```yaml
version: 4
object_types:
  Invoice:
    properties:
      invoice_id: {type: int, description: "Stable invoice identity."}
      customer_key:
        type: int
        source: customer_id
        visibility: internal
        description: "Internal binding key for the billed customer."
    links:
      customer:
        target: Customer
        description: "The customer billed."
        aliases: [billed customer]
        multiplicity:
          targets_per_source: zero_or_one
          sources_per_target: zero_or_many
        inverse:
          name: invoices
          description: "Invoices billed to this customer."
        binding:
          direct:
            pairs:
              - {source_property: customer_key, target_property: customer_id}
```

`visibility: internal` is valid only for a Property used by a Link binding or
an Object Type key.  Internal Properties are typed mapping values, not
recallable or projectable business Properties.  They allow direct Link pairs
to remain typed and semantic even when a source FK has no useful business name.

`multiplicity.targets_per_source` and
`multiplicity.sources_per_target` each use `exactly_one`, `zero_or_one`,
`one_or_many`, or `zero_or_many`.  They express relationship facts, including
optional participation.  They do not prescribe a SQL join operator.

Pure M:N associations use a `through` binding with ordered source and target
key columns.  If an association has business Properties, state, timestamps,
permissions, or an independent lifecycle, it is modeled as an Object Type with
two Links.  This makes its attributes and policies queryable instead of hiding
them in a relationship implementation.

Links may be self-referential and multiple Links may target the same Model.  A
Link name is a business role, not a target-derived name: `manager`,
`billing_customer`, and `shipping_customer` remain distinct navigations even
when they share a target Model.  A query never infers a shortest relationship
path; every join must match one unambiguous catalog Link template.

### Legacy normalization

T-Box versions 1–3 remain loadable during the migration.  Loading normalizes a
reciprocal Link pair into one catalog Navigation pair.  Legacy `pairs` map
directly.  Legacy `via` creates a synthetic internal binding Property on the
physical FK side, using the referenced key type.  Legacy `join_table` becomes
a `through` binding.  Legacy `condition` Links fail the modeled-query catalog
build with an authoring error that directs the author to use typed pairs, a
pure association, or a maintained SQL view.

T-Box v4 requires the canonical Link form, including its explicit object-form
inverse, and rejects duplicate inverse declarations. A migration linter
reports the selected canonical owner, any
non-isomorphic reciprocal mapping, synthetic binding Properties required, and
raw-condition Links that must be replaced.

## Query semantics

The root row grain is the outer `FROM` Model.  A Link changes neither that
grain nor an aggregate's meaning automatically.

- A to-one Link used to display an optional related value becomes a `LEFT
  JOIN`; a required Link may use an `INNER JOIN` only when the query explicitly
  asks to discard roots without a related row.
- “has/has no related rows” uses a correlated `EXISTS`/`NOT EXISTS` subquery
  built from the Link template, avoiding fan-out.
- A to-many Link in a root projection returns flat SQL rows.  Nested JSON
  response shaping is not part of the portable read profile.
- An aggregate over a root measure after a to-many join is rejected unless the
  query explicitly protects its grain with a pre-aggregation CTE or a
  semantically valid `DISTINCT` expression.  Counting joined children and
  aggregating a child measure are allowed.
- A Link predicate belongs in `WHERE` or a correlated subquery, not inside a
  modified join template.  Oda accepts only a catalog equality predicate in a
  `JOIN ... ON`; extra restrictions must be separate predicates.

The validator uses catalog types to require compatible comparison values,
aggregate inputs, grouping, and function arguments.  It produces structured
errors for unknown Models/Properties, physical identifiers, forbidden AST
nodes, illegal internal-key use, unknown parameters, noncanonical joins,
ambiguous relationship roles, invalid Link authoring, and grain-unsafe
aggregates.

## Safety, budgets, and execution

The request contract is:

```json
{
  "sql": "SELECT i.invoice_id FROM Invoice AS i WHERE i.invoice_date >= :from_date LIMIT 20",
  "parameters": {"from_date": "2026-01-01"},
  "digest": true,
  "include_refs": true
}
```

The service parses exactly one SQL statement, validates its AST and semantic
catalog references, checks every named parameter is supplied and no extra
parameter is supplied, renders the physical SQL, and executes it through a
read-only SQLAlchemy connection with bound parameters.  The service wraps or
rejects an outer query whose `LIMIT` exceeds `query.max_rows`; `OFFSET` is
bounded by `query.max_offset`.  Initial modeled SQL has no opaque cursor: an
agent expresses deterministic continuation with an explicit ordered keyset
predicate.

The existing tenant resolution, admission controls, statement timeout,
response-size budget, tracing, and result digest remain in force.  Query
fingerprints use canonicalized modeled SQL plus canonicalized parameter values
and the T-Box snapshot hash.  The audit event stores the canonical modeled SQL
and generated physical SQL only in the trusted server-side listener; transport
errors never return physical SQL or source mappings.

## Tool and transport contract

`query_abox` remains the read tool name but accepts `sql` and `parameters`,
not `query: Query`.  Its response remains `{items, truncated, digest?, ref?}`;
each item is a flat object whose keys are explicit SQL projection aliases.

`plan_abox_query` is removed rather than rebuilt as another structured query
language.  An Agent performs ordinary T-Box recall, expands the relevant
Models, optionally calls `find_entity_paths` and `inspect_abox`, then writes
Modeled SQL.  Dependent workflows use CTEs/subqueries or several independent
Modeled SQL calls; the old DSL workflow compiler is removed with the planner.

`get_ontology_entity` and generated MCP contracts add a compact `modeled_sql`
section containing projectable Properties, parameter types, permitted function
families, and exact Link join fragments.  `inspect_abox` keeps `sample`,
`stats`, and `values`, but executes through semantic Models and never samples
internal Properties by default.  This preserves the useful schema and sample
exploration loop before query generation.

REST, MCP, DemoAgent, CLI, Web, contract generation, skills, README, SPEC,
TOOLS, CONFIGURATION, and tests change in the same breaking release.  There is
no deployed dual-query surface and no DSL-to-Modeled-SQL translator.

## Module boundaries

The implementation replaces `oda.abox.query` and the current relational DSL
compiler with a focused `oda.abox.modeled_sql` package:

```text
abox/modeled_sql/
  catalog.py       T-Box snapshot -> immutable Models, Navigations, bindings
  profile.py       AST allowlist and type/function policy
  validate.py      semantic Model, Property, parameter, Link, and grain checks
  rewrite.py       semantic AST -> generated CTEs and physical SQLGlot AST
  execute.py       bound read-only execution and flat result shaping
```

`application.service.OdaService` remains the transport-independent facade.
It delegates query execution and inspection to modeled-SQL operations.
`context.planning`, `application.workflows`, and DSL-specific errors are
removed.  `context.relate` works over the normalized catalog navigation graph
so discovery and SQL validation share one relationship definition.

## Migration and compatibility

This is one breaking query release, developed behind tests but not deployed as
a long-lived dual path:

1. Add T-Box v4 parsing, legacy Link normalization, lint findings, and catalog
   tests without exposing a second public read endpoint.
2. Add the Modeled SQL catalog, AST validator, PostgreSQL rewriting, execution,
   safety checks, and golden tests for all query classes.
3. Switch `OdaService`, `query_abox`, REST/MCP contracts, the reference agent,
   and exploration to the new service in one contract change.
4. Delete the Query DSL, its relational compiler/executor paths, planner,
   dependent workflow compiler, and all DSL documentation/examples/tests.
5. Upgrade Chinook and ZYB T-Boxes to v4; run schema-drift, lint, contract,
   and end-to-end demo validation before release.

## Acceptance scenarios

The delivery is accepted only when all of the following run through the public
Modeled SQL tool and return no physical identifiers:

1. Filter and project `Invoice` fields with a typed named parameter.
2. Join `Invoice.customer`, including the nullable-customer case and the
   generated inverse `Customer.invoices` navigation.
3. Query tracks with no invoice lines through `NOT EXISTS`.
4. Aggregate invoice revenue by customer country without root-measure fan-out.
5. Aggregate a child measure across `Invoice.lines`, and reject an unsafe root
   measure after that to-many join.
6. Traverse a pure M:N Playlist/Track association through a generated bridge.
7. Join a self-reference and two distinct Customer roles without ambiguous
   relationship inference.
8. Validate composite direct and M:N key bindings.
9. Run a nested subquery and non-recursive CTE over Models only.
10. Reject a physical table, unprojectable/internal field, raw SQL command,
    extra or missing parameter, noncanonical join, unknown Model, and raw
    condition Link.
11. Preserve tenant/admission/timeout/row/response budgets, response digest,
    refs, error envelope, generated tool contracts, and demonstration flow.

## Non-goals

- Executing arbitrary user SQL or exposing physical database metadata;
- writes, Actions through SQL, stored procedures, DDL, or external tables;
- a custom SQL dialect, relationship syntax, or persistent query IR;
- automatic join/path inference from Model names;
- recursive graph traversal, nested relationship result shaping, or opaque
  cursor paging in the first release;
- a generic multi-database execution claim before dialect-specific integration
  tests exist.
