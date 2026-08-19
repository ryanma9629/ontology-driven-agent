# Write actions require approval; reads execute directly

SQL write actions are denied by default and require per-action approval or tenant pre-authorization; read-only SQL actions execute directly. HTTP actions have a separate switch because they reach outside the mapped database. Actions declare idempotency; non-idempotent actions return an `idempotency_key` for safe retries. SQL actions run in a transaction that rolls back on failure; HTTP actions report a committed/unknown outcome because they cannot be rolled back.

## Why

The ontology is the agent's world model, but actions are the agent's hands. Read is safe and low-latency, so it runs unchecked; write and external side effects are the only paths where a wrong decision causes irreversible damage, so they are gated by default.
