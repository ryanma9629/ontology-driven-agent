# Oda capabilities

Oda provides an ontology service that lets agents discover and inspect T-Box
concepts, retrieve grounded A-Box evidence through its Query DSL, and invoke
permissioned actions.

## Semantic Rules [experimental]

Rules are retrievable T-Box business definitions. When a question matches a
Rule, an agent can retrieve its name, purpose, definition, aliases, and
domains, then use that context to form normal `plan_abox_query` and
`query_abox` calls. Oda does not execute Rules as a separate rule engine.

This intentionally keeps policy meaning close to the ontology while avoiding a
second condition language, rule-specific runtime, or fabricated A-Box evidence.
