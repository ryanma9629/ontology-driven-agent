# Authoring a T-Box

An Oda T-Box is a business ontology mapped onto data. It should describe the
concepts an agent needs for reasoning, not simply reproduce the physical
database schema.

## Principle

Model the domain first, then bind it to data.

Good T-Box objects are business concepts:

- `Customer`
- `Invoice`
- `Album`
- `SupportEmployee`
- `Purchase`

Weak T-Box objects are usually implementation artifacts:

- `tbl_customer`
- `invoice_line_join`
- `dim_001`
- `v_customer_report_latest`

The same PostgreSQL table can support multiple business concepts, and a single
business concept can expose only the fields that are meaningful to agents.

## Recommended workflow

1. Identify the agent use cases.

   Ask what the agent needs to understand, compare, explain, verify, or act on.

2. Review the source database with your existing database tools.

   Use table definitions, keys, relationships, row counts, and representative
   values as evidence. Do not treat the physical schema as an ontology draft.

3. Define business object types.

   Choose names and descriptions from the domain language, not from table names.

4. Add properties only when they help the agent reason or query.

   Do not expose every source column by default.

5. Add semantic links.

   Link names should describe relationships such as `customer`, `invoices`,
   `tracks`, or `support_rep`, not only foreign-key column names.

6. Add safe actions only when the operation is part of the ontology contract.

   Read actions can package useful analytical queries. Write actions should be
   explicit, approval-aware, and idempotency-aware.

7. Validate:

   ```bash
   uv run oda validate <tbox.yaml>
   uv run oda validate <tbox.yaml> --strict
   uv run oda tbox-lint <tbox.yaml>
   uv run oda drift-check --tbox <tbox.yaml> --abox <postgres-dsn>
   ```

8. Evaluate recall:

   ```bash
   uv run oda eval-recall --tbox <tbox.yaml> --abox <postgres-dsn> --golden <golden.yaml>
   ```

## Minimal shape

```yaml
version: 2

domains:
  sales: "Customers, orders, invoices, and commercial activity."

object_types:
  Customer:
    description: "A person or company that buys products."
    domain: sales
    aliases: [buyer, client]
    source: customer
    key: { parts: [customer_id] }
    title: full_name
    properties:
      customer_id:
        type: int
        description: "Stable customer identity."
      full_name:
        type: string
        description: "The customer's display name."
        source: "first_name || ' ' || last_name"
      country:
        type: string
        description: "Country where the customer is located."
    links:
      invoices:
        target: Invoice
        cardinality: "1:N"
        inverse: customer
        description: "Invoices issued to this customer."
        source: { via: customer_id }

  Invoice:
    description: "A bill issued for a customer's purchase."
    domain: sales
    aliases: [bill]
    source: invoice
    key: { parts: [invoice_id] }
    title: invoice_id
    properties:
      invoice_id:
        type: int
        description: "Stable invoice identity."
      invoice_date:
        type: datetime
        description: "When the invoice was issued."
      total:
        type: decimal
        description: "Total amount billed."
    links:
      customer:
        target: Customer
        cardinality: "N:1"
        inverse: invoices
        description: "The customer billed by this invoice."
        source: { via: customer_id }
```

## Object types

Use PascalCase names. Each object type should have:

- `description`: what the concept means in business language.
- `domain`: a declared domain name when the ontology spans multiple areas.
- `source`: the PostgreSQL table or view that provides instances.
- `key.parts`: stable identity properties.
- `title`: a human-readable display property.
- `properties`, `links`, and optionally `actions`.

## Properties

Use snake_case names. Each property should have:

- `type`: scalar type such as `string`, `int`, `decimal`, `datetime`, `boolean`,
  `uuid`, `enum`, or `json`.
- `description`: what the property means.
- `source`: optional source column, expression, or path when it differs from the
  property name.

Do not expose technical columns unless they help the agent answer business
questions or provide necessary attribution.

## Links

Links are semantic relationships between object types. Each link should have:

- `target`
- `cardinality`
- `description`
- `source`
- `inverse` when a bidirectional relationship exists

Supported source forms include:

- `{ via: fk_column }`
- `{ join_table: table_name, left: source_id, right: target_id }`
- `{ pairs: [{ source_property, target_property }] }`
- `{ condition: "..." }` as an escape hatch

Prefer business relationship names over physical FK names.

## Actions

Actions expose permissioned operations as part of the ontology contract.

Each action needs:

- `description`
- `effect`: `sql` or `http`
- backend config: `sql` or `http`
- `idempotent` explicitly set for write actions
- described inputs and outputs

Use `dry_run` through `invoke_action` for previews. Write actions are
approval-gated unless policy allows them.

## Strict validation versus linting

`oda validate --strict` checks whether a T-Box is ready to serve as an Oda
contract. It is deterministic and suitable for CI.

`oda tbox-lint` checks deterministic quality signals that are useful during
authoring but should not be hard service-contract errors. It warns about
missing aliases, very short descriptions, isolated object types, large property
surfaces, technical source fields, physical-key link names, missing inverse
links, raw condition links, and non-idempotent write actions.

Linting still does not make subjective business-model decisions. It gives
review prompts for a human ontology author.

## Common mistakes

- Creating one object type per table without asking what concept the table
  represents.
- Exposing every source column as a property.
- Naming links after FK columns instead of relationships.
- Missing inverse links where users naturally ask questions in both directions.
- Treating a database schema dump as generated ontology.
- Adding write actions without explicit idempotency and approval expectations.
