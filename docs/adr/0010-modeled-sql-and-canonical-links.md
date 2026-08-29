# 0010: Use Modeled SQL and canonical Links for read-only A-Box queries

## Status

Accepted

## Decision

Oda will replace its public structured A-Box Query DSL with a constrained,
read-only Modeled SQL surface.  Object Types compile into semantic Models, and
the agent writes ordinary SQL only against those Models and their semantic
Properties.  The service validates and rewrites that SQL with SQLGlot before it
can refer to physical relations.  This does not add a semantic query IR: the
only persistent source model is the T-Box, and the semantic catalog is its
deterministic compiled view.

T-Box v4 Links are declared once with one physical binding and two navigation
roles: the declared role and a required, explicit object-form inverse. The
inverse name is a deterministic part of the authoring contract; it is not optional
and is generated only from that single declaration. A Link binding is
either typed Property equality pairs or a pure `through` association mapping.
`via` remains only as a legacy import shorthand and arbitrary join-condition
strings are not part of v4. An association with business attributes, state,
time, permissions, or an independent lifecycle is an Object Type, not a
many-to-many Link.

## Consequences

- Agents retain T-Box grounding, relationship discovery, and safe sample/data
  exploration, but no longer need a growing custom query language.
- Link semantics, optionality, join validation, fan-out-safe aggregation, and
  physical mapping are deterministic service responsibilities rather than LLM
  guesses.
- The initial physical target remains PostgreSQL.  Modeled SQL is a portable
  read profile, not a promise that all relational dialects are identical.
- This is a breaking public query-contract change.  The old DSL is not a
  long-lived compatibility surface and receives no new capabilities.
