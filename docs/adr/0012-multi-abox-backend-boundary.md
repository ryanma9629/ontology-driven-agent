# A-Box physical backends are separate from Modeled SQL semantics

Status: accepted

Oda keeps T-Box validation, canonical Links, query budgets, and response
semantics independent of the system that stores the A-Box. Validated Modeled
SQL is compiled and executed through an `ABoxBackend` boundary. The first
implementation is `PostgresABoxBackend`, which preserves the existing
PostgreSQL physical rewrite and SQLAlchemy execution path.

The service depends on an opaque compiled-query contract that exposes only the
effective execution budget. Physical SQL remains backend-private and, through
the optional `ABoxQueryDiagnostics` capability, may be returned solely as a
trusted diagnostic. Schema profiling is likewise an optional
`ABoxSchemaIntrospection` capability injected at composition time. The Web
transport therefore asks the service for a profile instead of constructing a
PostgreSQL inspector itself. Today the composition root supplies only
PostgreSQL implementations. A custom query backend that does not provide this
capability is reported as unsupported; it is never profiled through an
unrelated PostgreSQL engine.

Executable Link drift probes follow the same query-backend contract, so the
probe validates the selected backend's compilation and execution behavior.
PostgreSQL structural mapping inspection remains a PostgreSQL-specific
capability because it queries PostgreSQL catalog metadata.

T-Box Actions with `effect: sql` are a separate optional
`SqlActionProvider` capability. Their preview and atomic dispatch must target
the same physical A-Box as the Action mapping; a custom query backend without
such a provider rejects SQL Actions instead of accidentally running them on
the PostgreSQL control-plane store.

Every backend implementation must run the reusable conformance suite. It
asserts parameterized semantic reads, enforced row budgets, public result
shape, and response-byte truncation without inspecting physical query objects.
PostgreSQL is its first subject; a future backend adds its own physical fixture
and invokes the same assertions before it is exposed in composition.

SQLGlot is a parser and dialect renderer inside physical compilation; it is
not the A-Box abstraction itself. A new backend must establish its own mapping
semantics, parameter binding, type/null behavior, capability checks, metadata
and drift strategy, and execution safety. The PostgreSQL control-plane
features (recall index, tenant state, and durable Actions) remain PostgreSQL
until they are independently separated from the query-data plane.

This boundary deliberately does not promise that adding a dialect setting
enables an engine. Future backends can share validated Modeled SQL only where
they can honor its semantic and operational contract.
