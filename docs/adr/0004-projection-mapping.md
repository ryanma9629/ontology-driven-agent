# Projection-style mapping, not 1:1

The T-Box maps onto an existing PostgreSQL schema by projection, not by identity: an Object Type's `source` is a table or view; a Property's source is a column, JSON path, or SQL expression; a Link's source is a foreign key, join table, property pairs, or join condition. A business concept is not assumed to equal a table, a property is not assumed to equal a column, and a relationship is not assumed to equal a foreign key. T-Box v2 identity is specified separately in [ADR-0007](./0007-property-based-identity.md).

## Why

Business modeling and physical data modeling drift: one object may span several tables, one table may hold several concepts (discriminator columns), properties may be computed expressions or JSON paths, and an M:N join table may itself be a first-class object. Identity by primary key alone also fails for composite or natural keys, so T-Box v2 identifies an instance with explicit, property-based key parts.

## Consequences

- A SQL view is the escape hatch: when a concept's projection is too involved for the declarative forms, point its `source` at a view the customer maintains. The ontology stays the clean public interface; the mess lives in SQL.
- Simple cases degrade to syntax sugar (`source: <table>`, `source: <column>`, `source: { via: <fk> }`), so straightforward schemas pay nothing.
