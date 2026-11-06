# Ontoda

Ontology-driven agent infrastructure: a service that lets an agent query a project's ontology at runtime and inject the relevant schema and data into its context.

## Language

**Ontology**:
A formal description of a domain, split into a schema layer (T-Box) and an instance layer (A-Box), covering the domain's object types, properties, links, actions, and rules.
_Avoid_: taxonomy, knowledge graph

**T-Box**:
The schema layer of an ontology — the object types, properties, links, actions, and rules. Declared declaratively in YAML and versioned in git.
_Avoid_: schema, metamodel

**A-Box**:
The instance layer of an ontology — the actual objects and the links between them. The current implementation exposes existing PostgreSQL rows through the T-Box; its semantic definition does not require that physical representation.
_Avoid_: data, records

**Query backend**:
The deployment-owned implementation that compiles validated Modeled SQL and reads one physical A-Box. It is distinct from the A-Box itself and from the control plane; PostgreSQL is the current implementation.
_Avoid_: database container, SQL dialect

**A-Box capability**:
An optional backend operation beyond the required compile-and-execute query contract, such as trusted physical-SQL diagnostics or schema profiling. A transport requests the capability through the service rather than selecting a concrete backend.
_Avoid_: mandatory backend API, dialect setting

**Executable Link probe**:
A bounded Modeled SQL query used to verify that every semantic Link compiles and executes against the selected query backend. It is distinct from backend-specific structural schema inspection.
_Avoid_: PostgreSQL-only rewrite check, data quality query

**Backend conformance suite**:
Reusable semantic tests that every A-Box backend must pass with its own
physical fixture: parameter binding, bounded reads, public result shape, and
response-budget behavior. It does not inspect generated physical queries.
_Avoid_: dialect smoke test, SQL string snapshot

**Control plane**:
Oda-owned operational state and services, including recall, feedback, tenant state, durable Action records, and readiness. It is distinct from the query data plane even when both currently use PostgreSQL.
_Avoid_: A-Box, business data source

**Virtual mapping**:
The binding from a T-Box to an existing PostgreSQL schema so that A-Box instances are existing rows and no data is migrated. Projection-style: an Object Type's `source` is a table or view; a Property's source is a column, JSON path, or SQL expression; a canonical Link uses typed direct pairs or a pure-association through binding. Modeled SQL is rewritten into physical SQL.
_Avoid_: ETL, ingestion, materialization

**Typed object model**:
The ontology metamodel — five primitives: Object Type, Property, Link, Action, Rule.
_Avoid_: RDF/OWL, LPG, property graph

**Object Type**:
A class of things in the domain, e.g. an order or a customer.
_Avoid_: class, entity, node

**Property**:
A scalar attribute of an object type, e.g. an order's amount.
_Avoid_: attribute, field, column

**Link**:
A named semantic relationship between two object types, e.g. an order and its
customer. A Link owns one canonical binding and has a navigation role from its
declaring Object Type plus a required, explicit object-form inverse navigation
role from the target. The inverse name is deterministic authoring metadata and
not optional inference. The two roles describe one relationship, not duplicate
mappings.
_Avoid_: relation, edge, association

**Semantic Model**:
A queryable relational projection of one Object Type, exposing its business
Properties, identity, and Link keys without exposing physical storage names.
_Avoid_: view, table

**Modeled SQL**:
The constrained, read-only SQL surface over Semantic Models. It is ordinary SQL
over business model and Property names derived from the T-Box, rather than a
custom query language or physical database SQL.
_Avoid_: custom query language, physical SQL

**Derived Relation**:
The typed, explicitly labelled result of a Modeled SQL CTE or subquery. It is
not an Object Type or Link; two Derived Relations may be compared by compatible
output columns without inferring a business relationship.
_Avoid_: inferred link, identity link, temporary object type

**Key**:
The ordered local Properties that identify a single A-Box instance of an Object Type. Every v4 key part is a declared Property, so semantic identity is distinct from its physical PostgreSQL mapping; a key may be composite or natural.
_Avoid_: id, identifier, primary key

**Title**:
The local Property used as a compact human-readable label for an A-Box instance. It is distinct from the Key and required for T-Box v4 Object Types.
_Avoid_: display column, name field

**Action**:
A named, permissioned business operation on an Object Type with typed inputs
and outputs. Its declared effect is a read or write SQL binding, or a fixed
external HTTP binding. An Action is a T-Box capability, not one request to
perform it.
_Avoid_: method, function, command

**SQL Action provider**:
The optional deployment-owned capability that inspects and atomically executes
a T-Box `effect: sql` Action against its physical A-Box. PostgreSQL is the
current provider; query backends without one must reject SQL Actions.
_Avoid_: control-plane SQL, generic dialect switch

**Action Invocation**:
A service-owned, durable instance of one frozen Action intent for one tenant
and principal. It records preparation, approval, execution and outcome without
becoming another authored T-Box concept.
_Avoid_: action, job, workflow

**Calling principal**:
The application or service that connects to the Ontology Service. It is distinct
from any employee on whose behalf it requests an Action.
_Avoid_: end user, requester

**Requesting user**:
The employee on whose behalf a Calling principal requests an Action. The
employee's identity is distinct from the Calling principal's identity.
_Avoid_: Agent, service principal

**Action Inspection**:
Read-only evidence captured while preparing a write Action. It determines
whether the intended operation is currently allowed and may describe a public
prospective change; it is not the business write itself.
_Avoid_: dry run, simulated write

**Action Adapter**:
Deployment-owned logic that classifies and, when necessary, reconciles the
outcome of one fixed HTTP Action. It is not selected by an Agent or declared
as executable code in the T-Box.
_Avoid_: plugin argument, dynamic handler

**Rule**:
A retrievable T-Box business definition that clarifies a named business concept and its criteria. Its required authoring fields are `name` and `definition`; optional metadata includes `code`, `purpose`, `aliases`, and `domains`. Rules guide an Agent's ordinary Modeled SQL evidence gathering but are not independently executable and do not imply that data satisfies the definition.
_Avoid_: saved query, rule trigger, database constraint, data match

**Recall**:
Discovering which T-Box concepts are relevant to the current task, by exact match plus semantic similarity. Targets the T-Box only.
_Avoid_: lookup, search

**Modeled query**:
A deterministic fetch of A-Box instances by submitting validated Modeled SQL against Semantic Models; results are flat rows, not similarity matches.
_Avoid_: retrieval, recall

**T-Box snapshot**:
An immutable, content-hash-pinned version of a T-Box that a running tenant service uses until it is restarted or recreated. Oda does not host or pin Agent sessions.
_Avoid_: live schema, current schema, server session

**Schema version**:
The public `schema_ver` representation of the active T-Box snapshot hash. Discovery, inspection, and query results identify it; an external Agent can send it as `expected_schema_ver` to reject a query authored against a different ontology. It identifies semantic mappings, not A-Box data freshness.
_Avoid_: database version, data snapshot, session id

**Concept card**:
The unit returned by recall — a compact, typed summary of one T-Box concept such as an Object Type or Rule, without its full definition.
_Avoid_: snippet, summary, hit

**Schema drift**:
The state where a T-Box mapping no longer matches the physical PostgreSQL schema (a missing table, column, or constraint).
_Avoid_: mismatch, breakage

**Ontology Service**:
The standalone product — an HTTP service plus an agent SDK/tool through which agents query the ontology.
_Avoid_: ontology engine, knowledge service

**Agent Skill**:
Optional client-side guidance that helps an external Agent decide when and how
to use the Oda tool contract. A Skill complements the machine-readable MCP or
REST schema; it is not a server endpoint, a T-Box concept, or user memory.
_Avoid_: server prompt, tool schema, ontology rule

## BIRD Mini-Dev financial example

**Account Authorization**:
A recorded authority that gives one anonymized customer an owner or authorized-user role on one financial account. It is distinct from both the Customer and the Account.
_Avoid_: account holder, customer account

**Historical loan performance**:
The repayment state recorded for a loan in the financial dataset's historical snapshot. It is evidence for analysis, not a present credit assessment or servicing decision.
_Avoid_: current credit status, loan decision

**Gold result**:
The canonical rows returned by one validated BIRD gold SQL statement against a pinned benchmark A-Box. It is an evaluation oracle, not context supplied to an Agent.
_Avoid_: gold SQL, expected answer

**Result-equivalence evaluation**:
An evaluation that compares the normalized rows produced by an Agent's candidate evidence query with a Gold result. It assesses answer data rather than SQL text or prose quality.
_Avoid_: SQL-string match, answer grading

**Final evidence query**:
The Agent-designated, successfully executed Modeled SQL query whose complete result is submitted for comparison with a Gold result. Exploratory queries are not final evidence.
_Avoid_: last query, most recent query

**Preflight authorization**:
A service-issued reference to one validated Modeled SQL query, its bound parameters, and the T-Box snapshot under which it was checked. It authorizes a bounded execution of that exact query.
_Avoid_: SQL echo, Agent-side validation flag
