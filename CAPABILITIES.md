# Oda capabilities

Oda provides an ontology service that lets agents discover and inspect T-Box
concepts, retrieve grounded A-Box evidence through constrained read-only Modeled SQL, and invoke
permissioned actions.

## Agent-neutral query contract

The same nine public tools are exposed through REST, MCP, and the reference
demo. An external Agent owns conversation state and retry history; Oda returns
grounding, deterministic query validation, bounded evidence, and stateless
repair requirements.

`query_abox` defaults to execution. Its optional `mode="validate"` performs
the same parse, semantic validation, and physical compilation without querying
the A-Box. Discovery and inspection return `schema_ver`; pass it as
`expected_schema_ver` to prevent a query authored against an older ontology
from running. A successful validation is not an execution, freshness, or
answer-correctness claim.

## Semantic Rules [experimental]

Rules are retrievable T-Box business definitions. When a question matches a
Rule, an agent can retrieve its name, purpose, definition, aliases, and
domains, then use that context to write a normal `query_abox` Modeled SQL call.
Oda does not execute Rules as a separate rule engine.

This intentionally keeps policy meaning close to the ontology while avoiding a
second condition language, rule-specific runtime, or fabricated A-Box evidence.

## External Agent Skills

The repository includes optional client-side Skills for Agents that use Oda
through MCP or REST. They complement the machine-readable tool contract rather
than duplicate its schemas:

- `oda-ontology-discovery` grounds business terms in T-Box entities, links,
  properties, and Rule definitions before a query is constructed.
- `oda-abox-analysis` writes grounded Modeled SQL, preserves the evidence
  chain, and handles recoverable tool failures.
- `oda-conversation-context` carries an explicitly scoped cohort, filters, and
  prior evidence through multi-turn follow-up questions.

Skills are optional and run in the external Agent environment. They neither
add an Oda server endpoint nor require `chat.*` configuration.
