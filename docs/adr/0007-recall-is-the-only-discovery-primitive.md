# Recall is the only discovery primitive (no automatic T-Box injection)

The agent receives only the tool contracts at session start, not a dump of the T-Box. Concept discovery happens through `find_ontology_entities` on demand. This supersedes the "session-start overview injection" half of the earlier interaction decision: semantic recall already solves cold start (the agent does not need a preloaded map to know which concepts exist), while a preloaded overview costs tokens every session and injects noise even when the ontology is unused.

## Consequences

- An optional, opt-in domain index (domain names plus one line each, no object types) is available for tenants that want a visible domain boundary; it is off by default.
- Because recall is now the sole discovery entry point, its quality is product quality — hence the golden-set evaluation and online feedback loop.
