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

Models represent ontology Object Types. Join two Models only with the exact
hidden-key fragment supplied by `get_ontology_entity` for a declared Link:

```sql
SELECT t.track_id AS track_id, COUNT(*) AS sold
FROM Track AS t
JOIN InvoiceLine AS line ON t.__oda_track_id = line.__oda_track_key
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
