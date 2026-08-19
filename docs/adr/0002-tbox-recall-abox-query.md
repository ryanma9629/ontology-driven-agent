# Recall targets the T-Box; the A-Box is queried deterministically

During reasoning, the agent discovers relevant concepts by hybrid recall (exact match plus semantic similarity) over the T-Box only, because the T-Box is small, stable, and defines what can be known. Actual data is fetched with deterministic structured queries against the A-Box — never by similarity search over rows, since ranking instances by embedding would reintroduce the materialization that virtual mapping was chosen to avoid.

## Consequences

- The T-Box must carry rich human-readable descriptions (what a concept means, when an action applies, its constraints), because those descriptions are both what gets embedded and what gets injected into the agent's context. Bare table/column bindings are not enough for a general-purpose agent.
- Semantic search over text-valued instance data (documents, notes, article bodies) is explicitly out of scope for v1; if needed later it is a separate full-text/similarity capability, not part of the ontology layer.
