# Modeled SQL recipes

Use these forms after discovering the relevant T-Box Models and Properties.
All projections need an explicit `AS` alias, every Model/CTE/subquery needs an
alias, and outer queries must use `LIMIT <= 100` by default.

## Counts and temporal aggregation

`COUNT(*)` is the supported row-count form. It is not a projection wildcard.

```sql
SELECT COUNT(*) AS customer_count
FROM Customer AS c
```

Use ANSI-like `EXTRACT` for time buckets. A date supports `YEAR`, `MONTH`, and
`DAY`; a time supports `HOUR`, `MINUTE`, and `SECOND`; a timestamp supports all
six. It returns an integer.

```sql
SELECT EXTRACT(YEAR FROM i.invoice_date) AS year, SUM(i.total) AS sales
FROM Invoice AS i
GROUP BY EXTRACT(YEAR FROM i.invoice_date)
ORDER BY year
LIMIT 10
```

Use `CAST('2025-01-01' AS DATE)` when comparing against a typed temporal
literal. Use `SUBSTRING`, not `SUBSTR`, and `VARCHAR`, not `TEXT`.

## Links and derived relations

Models represent ontology Object Types. Join two Models by naming a declared
T-Box Link; Oda compiles the relationship keys privately:

```sql
SELECT t.track_id AS track_id, COUNT(*) AS sold
FROM Track AS t
JOIN InvoiceLine AS line ON t.invoice_lines = line
GROUP BY t.track_id
ORDER BY sold DESC
LIMIT 1
```

A **Derived Relation** is an explicitly labelled CTE or subquery result, not a
Link. Two Derived Relations may use `INNER JOIN` or `LEFT JOIN` with one or
more direct equalities between compatible public output columns. Do not join a
Model directly to a Derived Relation.

```sql
WITH listed_prices AS (
  SELECT t.unit_price AS unit_price FROM Track AS t
), charged_prices AS (
  SELECT line.unit_price AS unit_price FROM InvoiceLine AS line
)
SELECT listed_prices.unit_price AS unit_price
FROM listed_prices AS listed_prices
JOIN charged_prices AS charged_prices
  ON listed_prices.unit_price = charged_prices.unit_price
LIMIT 20
```

Use `ORDER BY ... LIMIT 1` for a single top result. Do not create a top-value
CTE and join it back to a Model merely to recover that same row.

## Static preflight and evidence boundaries

Before execution, the Reference Agent preflights a newly authored statement with
`query_abox` using the exact same `sql` and `parameters`, plus `mode="validate"`.
It executes only after that matching preflight succeeds; a changed statement,
parameters, or expected schema version requires a new preflight. Oda then parses,
validates, and rewrites the Modeled SQL without opening a database connection. The result contains
`valid`, `schema_ver`, typed output `columns`, and `effective_limit`; it never
contains rows or physical SQL. Validation proves only the static semantic and
compiler path, not data availability, mapping freshness, or answer quality.

Use the `schema_ver` returned by `find_ontology_entities` or
`get_ontology_entity` as `expected_schema_ver` on validation or execution when
the query must use the ontology version just inspected. A mismatch should cause
the Agent to re-ground, not blindly retry the prior query.

Executed results retain `items` and `truncated`, and add metadata including
typed columns, the effective limit, truncation reasons, and whether references
are absent, query-level, or row-level. Treat a truncated result as bounded
evidence rather than a complete population.

## Multi-Model analysis

For a query that spans Models, call `find_entity_paths` first. Pass the returned
ordered public Link names as `link_path` to `get_modeled_sql_recipe`; it returns
one composed public `FROM` / `JOIN` skeleton and aliases for that exact route.
It never returns relationship keys or physical mappings.

Declared self Links are supported too. The returned `path_aliases` distinguishes
each occurrence, for example `Employee AS employee` and `Employee AS employee_2`
for `employee.reports_to = employee_2`; do not collapse those aliases by Model name.

If the route contains a to-many Link and the measure belongs to the root Model,
use the returned root-measure pre-aggregation CTE scaffold. It first reduces
each root Key and group value to one row with the root measure, then sums those
rows by group. Fill its key, measure, group, and alias placeholders only with
discovered public names. A to-many route can make the requested aggregation
semantically ambiguous; the scaffold prevents accidental repeated root rows
within a group but does not guess the intended business grain. One root may
still contribute its whole measure to multiple groups.

### Cost-controlled aggregate and segment plans

For a multi-Model aggregate, use `multi_model_aggregate` with the ordered
public `link_path`. It produces one public-Link-path aggregate bounded to 20
rows. Use it when a ranked summary is sufficient and no per-segment detail is
needed.

For a question that may need a follow-up only for the most important groups,
use `segmented_aggregate`. Its `identify_segments` stage uses a labelled CTE,
returns at most 10 `segment_value` / `metric` rows, and must run first. Its
optional `drill_down_segments` stage accepts one `:segment_value` returned by
that result, returns at most 20 rows, and may run for at most three segments.
Do not invent segment values or issue a drill-down for every group.

Each stage is ordinary Modeled SQL: replace placeholders only with discovered
public Properties and their owning Models, retain all explicit aliases, and
static-preflight the exact statement before A-Box execution. When the identify
stage already answers the question, stop and answer from that aggregate
evidence.
