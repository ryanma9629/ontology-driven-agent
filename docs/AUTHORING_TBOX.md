# Authoring a T-Box

An Oda T-Box is a business ontology mapped onto data. It describes the concepts an agent needs to understand, query, and act on; it is not a database schema dump.

## Principle

Model the domain first, then bind it to data. Good object types use business language such as `Customer`, `Invoice`, `Album`, or `Purchase`. Avoid physical implementation artifacts such as `tbl_customer`, `invoice_line_join`, or `dim_001`.

The same source table can support several business concepts, and a concept should expose only the fields that help an agent reason or answer questions.

## Recommended workflow

1. Identify agent use cases: what must it understand, compare, explain, verify, or act on?
2. Review source tables, keys, relationships, row counts, and representative values as evidence — not as an ontology draft.
3. Define business object types and descriptions in the domain's language.
4. Add only meaningful properties and semantic links.
5. Add permissioned actions only when they are part of the ontology contract.
6. Add semantic Rules when a business term needs a precise shared definition.
7. Validate and review the T-Box:

   ```bash
   uv run oda validate <tbox.yaml>
   uv run oda validate <tbox.yaml> --strict
   uv run oda tbox-lint <tbox.yaml>
   uv run oda drift-check --tbox <tbox.yaml> --abox <postgres-dsn>
   ```

8. Evaluate recall with your own golden queries:

   ```bash
   uv run oda eval-recall --tbox <tbox.yaml> --abox <postgres-dsn> --golden <golden.yaml>
   ```

## Minimal shape

```yaml
version: 4
domains:
  sales: "Customers, invoices, and commercial activity."
object_types:
  Customer:
    description: "A person or organization that buys products."
    domain: sales
    aliases: [buyer, client]
    source: customer
    key: {parts: [customer_id]}
    title: full_name
    properties:
      customer_id: {type: int, description: "Stable customer identity."}
      full_name:
        type: string
        description: "The customer's display name."
        source: "first_name || ' ' || last_name"
  Invoice:
    description: "A bill issued for a customer's purchase."
    domain: sales
    source: invoice
    key: {parts: [invoice_id]}
    title: invoice_id
    properties:
      invoice_id: {type: int, description: "Stable invoice identity."}
      total: {type: decimal, description: "Total amount billed."}
      customer_key:
        type: int
        source: customer_id
        visibility: internal
        description: "Internal binding key for the billed customer."
    links:
      customer:
        target: Customer
        description: "The customer billed by this invoice."
        multiplicity:
          targets_per_source: zero_or_one
          sources_per_target: zero_or_many
        inverse:
          name: invoices
          description: "Invoices issued to this customer."
        binding:
          direct:
            pairs:
              - source_property: customer_key
                target_property: customer_id
```

## Object types

Use PascalCase object type names. Each object type needs a business `description`, optional declared `domain`, source relation, stable `key.parts`, readable `title`, and its semantic `properties`, `links`, and optional `actions`.

## Properties

Use snake_case property names. A property has a scalar `type` such as `string`, `int`, `decimal`, `datetime`, `boolean`, `uuid`, `enum`, or `json`, plus a business `description`. Use `source` only when the source expression or column differs from the property name. Public Properties are recallable and projectable in Modeled SQL. Use `visibility: internal` only for a key or a typed direct-Link binding; internal Properties are never recalled or projected.

## Links

Links are semantic relationships between object types. In T-Box v4, declare each relationship exactly once on its canonical owner. It needs `target`, `description`, two-sided `multiplicity`, an object-form `inverse`, and one `binding`. The inverse navigation is generated for the target; do not declare a reciprocal Link.

Use `binding.direct.pairs` for ordered, typed Property equalities. Use `binding.through` for a pure association table, whose `source_columns` and `target_columns` follow the source and target key order. If the association has business fields, lifecycle, or policies, make it an Object Type with two Links instead. Raw SQL conditions, `via`, and independent reciprocal mappings are legacy-only and cannot be authored in v4. Prefer business roles such as `customer`, `invoices`, `tracks`, or `support_rep` over physical foreign-key names.

## Actions

Actions expose permissioned operations. Each action needs a `description`, `effect` (`sql` or `http`), matching backend configuration, and explicit `idempotent` behavior for writes. Describe inputs and outputs; aliases and parameter bounds are optional. `ObjectType.actions` remains the only authored Action contract. Public discovery derives input/output schemas, mutability and mode support without exposing executable bindings.

Use `invoke_action(mode="preview")` for preparation, `mode="execute"` to submit or continue, and `mode="status"` to read the recorded outcome. All modes require explicit deployment grants. Writes require a caller-supplied idempotency key from their first preview and either trusted approval or named preauthorization. Approval never executes. The legacy `dry_run`, numeric `approval_id`, and blanket write bypass are rejected.

A SQL write must have `inspection_statement`: a reviewed, read-only query returning at most one row with `allowed`, private JSON `state`, and optional `preview` (an array of public Property/Link before/after changes). This inspection must enforce visibility of the target and any referenced objects. It is rechecked before execution. Missing inspection disables the write; rollback-based simulated writes are not previews. Ordinary SQL bindings contain one statement, with a configured `max_affected_rows` limit. Declared outputs form one validated object; encode collections in a declared JSON output. Decimal values cross the public boundary as exact strings.

Transactional PostgreSQL bindings and fixed HTTP bindings are executable.
An HTTP binding contains a fixed `method`, `url`, optional static `headers`,
optional `auth` credential reference, optional JSON `body_template`, `timeout`,
and `write` flag. In `body_template`, a string that is exactly `$parameter`
substitutes one Action input or target-key value; embedded interpolation is not
supported. Deployment code, not the T-Box, registers an adapter by exact
`Concept.action` to classify responses, declare an idempotency header for
writes, and (when needed) reconcile asynchronous handles. Do not put secrets,
provider-specific response schemas, or code references in the T-Box.

HTTP writes use the same preview/execute/status, approval, and idempotency
lifecycle as SQL writes. Oda never retries an uncertain HTTP mutation. A 202
style asynchronous response must be explicitly adapter-classified with a
usable operation handle; its later reconciliation is trusted operations work,
not an Agent request. The Chinook example demonstrates production-shaped SQL
inspection/output bindings and a non-mutating lifecycle check. See [Action
implementation status](ACTION_IMPLEMENTATION_STATUS.md).

## Rules (T-Box v4) [experimental]

A Rule is a retrievable business definition. It gives an agent a shared and precise interpretation of a domain term, then the agent writes ordinary Modeled SQL with `query_abox` to obtain data evidence. Rules are not independently executable and do not introduce a second condition language.

Rules require version 3 or later; new canonical Link authoring uses `version: 4`. Rule map keys use `snake_case` and are the canonical identifiers used by tools. `name` and `definition` are required; `code`, `purpose`, `aliases`, and `domains` are optional.

```yaml
version: 4
domains:
  customer: "Customer profiles and review criteria."
object_types:
  Customer:
    description: "A person or company that buys products."
    domain: customer
    source: customer
    key: {parts: [customer_id]}
    title: customer_id
    properties:
      customer_id: {type: int, description: "Stable customer identity."}
rules:
  customer_needs_review:
    code: "R001"
    name: "Customer needs review"
    purpose: "Provide a common policy term for service conversations."
    definition: "A customer needs review when the approved business policy identifies material changes in their account activity."
    aliases: [review customer]
    domains: [customer]
```

Put the complete business definition in `definition`, including relevant thresholds, period, and scope when they are part of the term. `purpose` says why the term exists; it is not a substitute for the definition. Do not embed SQL, code, or evaluation instructions in Rules: the agent should discover related object types and construct a normal Modeled SQL A-Box query using the definition as context.

## Strict validation versus linting

`oda validate --strict` checks whether a T-Box is structurally ready to serve as an Oda contract. It is deterministic and suitable for CI.

`oda tbox-lint` produces deterministic authoring-quality warnings. It can flag missing aliases, very short descriptions, isolated object types, large property surfaces, technical source fields, physical-key link names, missing inverse links, raw condition links, and non-idempotent write actions. It does not make subjective business-model decisions.

## Common mistakes

- Creating one object type per table without asking what business concept it represents.
- Exposing every source column as a property.
- Naming links after FK columns instead of relationships.
- Missing inverse links where users naturally ask questions both ways.
- Treating a database schema dump as generated ontology.
- Adding write actions without explicit idempotency and approval expectations.
- Treating a Rule definition as executable code instead of context for normal A-Box planning.
