# Ontoda

Ontology-driven agent infrastructure: a service that lets an agent query a project's ontology at runtime and inject the relevant schema and data into its context.

## Language

**Ontology**:
A formal description of a domain, split into a schema layer (T-Box) and an instance layer (A-Box), covering the domain's object types, properties, links, actions, and rules.
_Avoid_: taxonomy, knowledge graph

**T-Box**:
The schema layer of an ontology — the object types, properties, links, actions, and rules. Declared declaratively (YAML/DSL) and versioned in git.
_Avoid_: schema, metamodel

**A-Box**:
The instance layer of an ontology — the actual objects and the links between them. In Ontoda these are rows in an existing PostgreSQL database, exposed through the T-Box.
_Avoid_: data, records

**Virtual mapping**:
The binding from a T-Box to an existing PostgreSQL schema so that A-Box instances are existing rows and no data is migrated. Projection-style: an Object Type's `source` is a table or view; a Property's source is a column, JSON path, or SQL expression; a Link's source is a foreign key, join table, property pairs, or join condition. Ontology queries are rewritten into SQL.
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
A named relationship between two object types, e.g. an order and its customer.
_Avoid_: relation, edge, association

**Key**:
The ordered local Properties that identify a single A-Box instance of an Object Type. In T-Box v2, every key part is a declared Property, so semantic identity is distinct from its physical PostgreSQL mapping; a key may be composite or natural.
_Avoid_: id, identifier, primary key

**Title**:
The local Property used as a compact human-readable label for an A-Box instance. It is distinct from the Key and required for T-Box v2 Object Types.
_Avoid_: display column, name field

**Action**:
A named, permissioned operation on an object type with typed inputs and outputs, executable against the mapped database (a parameterized SQL write) or an external HTTP endpoint.
_Avoid_: method, function, command

**Rule**:
A T-Box business criterion that states when a business outcome applies to a subject Object Type. A Rule may have a deterministic implementation, but remains a valid business definition without one.
_Avoid_: saved query, prompt instruction, database constraint

**Rule Implementation**:
An optional deterministic realization of a Rule. It is distinct from the Rule's authoritative business meaning.
_Avoid_: rule text, generated SQL, LLM reasoning

**Rule Evaluation**:
One execution of a Rule against a pinned T-Box snapshot, an A-Box state, and explicit evaluation inputs.
_Avoid_: inference session, rule trigger

**Rule Match**:
A positive Rule Evaluation result bound to one subject A-Box instance and its evidence. It is ephemeral unless a separate Object Type and approved process explicitly persist it.
_Avoid_: tag, stored fact, materialized rule

**Recall**:
Discovering which T-Box concepts are relevant to the current task, by exact match plus semantic similarity. Targets the T-Box only.
_Avoid_: lookup, search

**Structured query**:
A deterministic fetch of A-Box instances by submitting a typed query against the T-Box; results are rows, not similarity matches.
_Avoid_: retrieval, recall

**T-Box snapshot**:
An immutable, content-hash-pinned version of a T-Box that a tenant runs against; sessions stay on the snapshot they started with.
_Avoid_: live schema, current schema

**Concept card**:
The unit returned by recall — a compact, typed summary of one T-Box concept such as an Object Type or Rule, without its full definition.
_Avoid_: snippet, summary, hit

**Schema drift**:
The state where a T-Box mapping no longer matches the physical PostgreSQL schema (a missing table, column, or constraint).
_Avoid_: mismatch, breakage

**Ontology Service**:
The standalone product — an HTTP service plus an agent SDK/tool through which agents query the ontology.
_Avoid_: ontology engine, knowledge service
