# T-Box snapshots are versioned; running services do not hot reload

A running service binds each tenant to an immutable T-Box snapshot identified by a content hash. The service does not hot reload the T-Box under active tool calls; production changes take effect by restarting or recreating the service with the new T-Box. Snapshot garbage collection is age-based in v1 (`oda snapshots gc`). Service-side session pinning is intentionally out of scope per ADR-0009. Public discovery and inspection expose the active hash as `schema_ver`; an Agent can send it as `expected_schema_ver` to reject a query that would otherwise run against a changed snapshot.

## Why

Hot reloading a T-Box under a running agent corrupts the agent's frame: concepts the model just recalled would silently change meaning or disappear between turns. Pinning by content hash (not a mutable "latest") makes the ontology snapshot deterministic and reproducible while keeping the service stateless with respect to agent sessions.

## Consequences

- Mapping drift is checked at load time against `information_schema` and reported as warnings; at query time a broken mapping surfaces as a `schema_drift` error, never a silent empty result.
- Snapshot GC does not inspect agent sessions in v1; operators choose an age threshold appropriate for their deployment.
- `expected_schema_ver` compares only with the active in-memory snapshot. It does not select or execute a retired snapshot, and it is not a database-data version.
