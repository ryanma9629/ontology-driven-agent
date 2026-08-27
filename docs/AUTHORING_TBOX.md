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

## Rules (T-Box v3) [experimental]

A Rule is a business criterion for a subject Object Type. Rules require
`version: 3`; v1 and v2 files remain readable but cannot declare top-level
`rules`.

Rule support is experimental. Treat it as a bounded authoring and evaluation
surface for selected deterministic criteria, not as a complete business-rule
engine or a guarantee that every real-world rule can be executed by the current
DSL.

The `statement` is the authoritative, human-readable criterion. The `outcome`
is the stable name and description for a positive match. An `implementation`
is optional: a semantic-only Rule is still indexed, recalled, expanded, and
related, but `evaluate_rule` returns `rule_not_executable`. Do not turn a
missing implementation into an agent-generated query at runtime.

An executable Rule is deterministic and intentionally bounded. It may use only
the existing Query DSL and the workflow forms below. It does not accept
arbitrary SQL, Python, JavaScript, string interpolation, continuous evaluation,
or a second condition language.

### Semantic-only Rule

This complete valid YAML defines a Rule without an implementation:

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
  CustomerNeedsReview:
    display_name: "Customer needs review"
    description: "Captures the documented policy for customers needing review."
    subject: Customer
    statement: "A customer needs review under the approved business policy."
    outcome:
      name: customer_needs_review
      description: "The customer requires a business review."
```

### Constants, inputs, and exact template nodes

Constants are immutable parts of Rule identity: callers cannot override them.
Inputs are typed scalar values supplied for one evaluation, such as an
assessment date. Use scalar types supported by T-Box properties; enum inputs
and constants also declare their permitted `values`.

Bind a value only with an exact one-key mapping: `{"$input": name}` or
`{"$constant": name}`. The mapping must contain no other keys. The binder
recurses through Query DSL data, but never evaluates strings, arithmetic, SQL,
or code. For example, `"total >= $constant.minimum_total"` is invalid; use a
Query DSL comparison with `{"$constant": minimum_total}` instead.

### Single Query Rule

A single Query implementation has exactly one `query` (not a `workflow`) and
a mapping-form `scope_bindings`. `result.subject_key` maps every key part of the
subject Object Type to a field produced by the Query. `scope_bindings` maps a
subject key part to a Query property path where a requested subject can be
safely injected.

```yaml
version: 3
domains:
  sales: "Invoices and sale amounts."
object_types:
  Invoice:
    description: "A bill issued for a completed purchase."
    domain: sales
    source: invoice
    key: {parts: [invoice_id]}
    title: invoice_id
    properties:
      invoice_id: {type: int, description: "Stable invoice identity."}
      total: {type: decimal, description: "Total amount billed."}
      issued_on: {type: date, description: "Date the invoice was issued."}
rules:
  HighValueInvoice:
    display_name: "High-value invoice"
    description: "Identifies invoices meeting the fixed review threshold."
    aliases: [large invoice]
    domains: [sales]
    subject: Invoice
    statement: "An invoice matches when its total meets the immutable threshold."
    uses: {object_types: [Invoice], rules: []}
    constants:
      minimum_total:
        type: decimal
        value: "1000.00"
        description: "Fixed amount at which an invoice is considered high value."
    inputs:
      as_of:
        type: date
        description: "Latest invoice issue date included in this evaluation."
    outcome:
      name: high_value_invoice
      description: "The invoice meets the high-value review threshold."
    implementation:
      query:
        select: Invoice
        where:
          issued_on: {$lte: {"$input": as_of}}
          total: {$gte: {"$constant": minimum_total}}
        project: [invoice_id, total, issued_on]
      result:
        subject_key: {invoice_id: invoice_id}
        scope_bindings: {invoice_id: invoice_id}
```

### Composite workflow Rule

A workflow implementation has exactly one `workflow` (not a top-level
`query`). Each step has exactly one of `query`, `rule`, or `combine`; `inputs`
are permitted only on a `rule` step. A `combine` uses `all_of` (intersection),
`any_of` (union), or `exclude` (first set minus subsequent sets). Declare every
selected Object Type in `uses.object_types` and every dependency Rule in
`uses.rules`.

For workflow form, `scope_bindings` is a list. Each binding names a Query
`step`, one subject-key field, and a `to_filter` Query property path. It never
injects scope into a Rule step or a combine step.

```yaml
version: 3
domains:
  sales: "Invoices and sale amounts."
object_types:
  Invoice:
    description: "A bill issued for a completed purchase."
    domain: sales
    source: invoice
    key: {parts: [invoice_id]}
    title: invoice_id
    properties:
      invoice_id: {type: int, description: "Stable invoice identity."}
      total: {type: decimal, description: "Total amount billed."}
rules:
  InvoiceOverMinimum:
    display_name: "Invoice over minimum"
    description: "Finds invoices above the fixed amount used for this example."
    subject: Invoice
    statement: "An invoice matches when its total is at least 1000.00."
    uses: {object_types: [Invoice], rules: []}
    constants:
      minimum_total:
        type: decimal
        value: "1000.00"
        description: "Fixed amount used by the deterministic example."
    outcome:
      name: invoice_over_minimum
      description: "The invoice is above the fixed amount."
    implementation:
      query:
        select: Invoice
        where: {total: {$gte: {"$constant": minimum_total}}}
        project: [invoice_id, total]
      result:
        subject_key: {invoice_id: invoice_id}
        scope_bindings: {invoice_id: invoice_id}
  HighValueInvoice:
    display_name: "High-value invoice"
    description: "Combines a dependent threshold Rule with the assessed invoice set."
    subject: Invoice
    statement: "An assessable invoice matches when it is above the fixed amount."
    uses: {object_types: [Invoice], rules: [InvoiceOverMinimum]}
    outcome:
      name: high_value_invoice
      description: "The invoice is assessable and above the fixed amount."
    implementation:
      workflow:
        steps:
          - id: threshold_match
            rule: InvoiceOverMinimum
          - id: assessed_invoices
            query:
              select: Invoice
              project: [invoice_id]
          - id: matched
            combine: {operator: all_of, inputs: [threshold_match, assessed_invoices]}
        result_step: matched
        assessed_step: assessed_invoices
      result:
        subject_key: {invoice_id: invoice_id}
        scope_bindings:
          - step: assessed_invoices
            subject_key: invoice_id
            to_filter: invoice_id
```

`result_step` is the positive match set. `assessed_step` is optional, but when
present it establishes the assessed subjects: a scoped subject absent from the
result is `not_matched` only if it is in that set. Without it, an absent scoped
subject is `indeterminate`, never implicitly `not_matched`.

Workflow Rule dependencies and combine inputs form an acyclic graph. Recursive
or cyclic Rule dependencies are rejected rather than repeatedly evaluated.

### Validate Rules

Use strict validation for the structural service contract and lint for
deterministic authoring-quality warnings:

```bash
uv run oda validate <tbox.yaml> --strict
uv run oda tbox-lint <tbox.yaml>
```

Strict validation checks Rule descriptions, outcomes, inputs, constants,
references, result keys, template-backed Query DSL, implementation form, and
workflow graph validity. Lint is non-blocking: it can flag missing aliases,
unused or undeclared dependencies, and isolated Rules. Fix validation errors
before service startup; use lint findings as concrete review prompts.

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
