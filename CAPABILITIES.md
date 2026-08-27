# Oda capabilities

Oda provides an ontology service that lets agents discover and inspect T-Box
concepts, retrieve grounded A-Box evidence through its Query DSL, and invoke
permissioned actions.

## Deterministic Rules [experimental]

Oda supports semantic-only Rules and deterministic Rules expressible by the
current Query DSL and bounded orchestration. An executable Rule may use typed
inputs, immutable constants, a single Query, or an acyclic workflow that
combines Query and dependent-Rule subject sets. A semantic-only Rule remains
discoverable but cannot be evaluated.

This capability is experimental and deliberately not a general-purpose rule
engine: Oda does not provide continuous evaluation, event scheduling, forward
chaining, arbitrary SQL, Python, JavaScript, or automatic persistence of Rule
matches. The current coverage is intentionally bounded rather than complete
industrial coverage.
