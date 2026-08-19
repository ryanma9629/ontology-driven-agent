# T-Box snapshots are versioned and session-locked (no hot reload)

A running service pins each tenant to an immutable T-Box snapshot identified by a content hash; sessions stay on the snapshot they started with so the ontology cannot change mid-reasoning, and tenants upgrade explicitly. There is no file-watch hot reload in production; development iterates by restart.

## Why

Hot reloading a T-Box under a running agent corrupts the agent's frame: concepts the model just recalled would silently change meaning or disappear between turns. Pinning by content hash (not a mutable "latest") makes a session's ontology deterministic and reproducible.

## Consequences

- Mapping drift is checked at load time against `information_schema` and reported as warnings; at query time a broken mapping surfaces as a `schema_drift` error, never a silent empty result.
