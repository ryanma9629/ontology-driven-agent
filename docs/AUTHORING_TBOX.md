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
version: 2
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
    links:
      invoices:
        target: Invoice
        cardinality: "1:N"
        inverse: customer
        description: "Invoices issued to this customer."
        source: {via: customer_id}
  Invoice:
    description: "A bill issued for a customer's purchase."
    domain: sales
    source: invoice
    key: {parts: [invoice_id]}
    title: invoice_id
    properties:
      invoice_id: {type: int, description: "Stable invoice identity."}
      total: {type: decimal, description: "Total amount billed."}
    links:
      customer:
        target: Customer
        cardinality: "N:1"
        inverse: invoices
        description: "The customer billed by this invoice."
        source: {via: customer_id}
```

## Object types

Use PascalCase object type names. Each object type needs a business `description`, optional declared `domain`, source relation, stable `key.parts`, readable `title`, and its semantic `properties`, `links`, and optional `actions`.

## Properties

Use snake_case property names. A property has a scalar `type` such as `string`, `int`, `decimal`, `datetime`, `boolean`, `uuid`, `enum`, or `json`, plus a business `description`. Use `source` only when the source expression or column differs from the property name. Do not expose technical fields unless necessary for an answer or attribution.

## Links

Links are semantic relationships between object types. Every link needs `target`, `cardinality`, `description`, and `source`; add `inverse` where users naturally ask questions in both directions.

Supported source forms include `{via: fk_column}`, `{join_table: table_name, left: source_id, right: target_id}`, `{pairs: [{source_property, target_property}]}`, and `{condition: "..."}` as an escape hatch. Prefer names such as `customer`, `invoices`, `tracks`, or `support_rep` over physical foreign-key names.

## Actions

Actions expose permissioned operations. Each action needs a `description`, `effect` (`sql` or `http`), matching backend configuration, and explicit `idempotent` behavior for writes. Describe inputs and outputs. Use `dry_run` through `invoke_action` for previews; write actions are approval-gated unless policy permits them.

## Rules (T-Box v3) [experimental]

A Rule is a retrievable business definition. It gives an agent a shared and precise interpretation of a domain term, then the agent uses ordinary `plan_abox_query` and `query_abox` calls to obtain data evidence. Rules are not independently executable and do not introduce a second condition language.

Rules require `version: 3`; v1 and v2 T-Boxes remain readable but cannot declare top-level `rules`. Rule map keys use `snake_case` and are the canonical identifiers used by tools. `name` and `definition` are required; `code`, `purpose`, `aliases`, and `domains` are optional.

```yaml
version: 3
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

Put the complete business definition in `definition`, including relevant thresholds, period, and scope when they are part of the term. `purpose` says why the term exists; it is not a substitute for the definition. Do not embed SQL, DSL snippets, code, or evaluation instructions in Rules: the agent should discover related object types and construct a normal A-Box query using the definition as context.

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
