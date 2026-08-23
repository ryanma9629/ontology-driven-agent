# 0007: Use property-based identity in T-Box v2

## Status

Accepted

## Context

The v1 `key` was a raw column string. It could not model composite keys, did
not have a type or description, and made Link mappings scalar-only. It also
overloaded a business identity decision with a physical mapping detail.

## Decision

T-Box v2 represents a Key as ordered references to declared Properties. Each
Property remains responsible for its PostgreSQL mapping. Object Types have a
separate title Property for agent-facing identification. Direct composite Links
map source Properties to target Properties; composite M:N bindings align
ordered join-table columns to each side's Key parts.

## Consequences

Identity is queryable, typed, explainable, and composable in joins. Existing
v1 files remain parseable with their scalar-key shorthand. New v2 Object Types
must declare their identity and title explicitly.
