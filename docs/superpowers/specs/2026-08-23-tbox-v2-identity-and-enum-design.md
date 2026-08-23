# T-Box v2 identity and enum design

## Goal

Make the declared T-Box contract executable and give every v2 Object Type a
stable, typed identity and a human-readable title, while retaining v1 parsing
for existing tenants.

## Included

- Require descriptions on Object Type Properties.
- Correct the mapping contract: an Object Type source is a PostgreSQL table or
  view; complex mappings must use a view.
- Add T-Box `version: 2`.
- Add composite `key.parts` whose values are declared Property names, and a
  required `title` Property reference for v2 Object Types.
- Add composite Link mappings and composite M:N join-table bindings.
- Make enum values semantic records: literal value, required description, and
  optional aliases in v2.
- Update query compilation, deferred traversals, mapping drift checks, action
  key binding, docs, and Chinook to consume these semantics.

## Excluded

Value types, structs, shared properties, interfaces, derived-property DSL,
`required`, classification/security, lifecycle status, and new Action schema
features are explicitly out of scope.

## Compatibility

`version: 1` remains valid. It keeps the scalar `key: some_column` shorthand,
legacy Link forms (`via`, scalar `left` and `right`), and enum literal lists.
It does not gain a title requirement. New documents use `version: 2`.

## v2 shape

```yaml
version: 2
object_types:
  Order:
    description: "A customer's request for goods."
    source: orders
    properties:
      tenant_id:
        type: uuid
        source: tenant_id
        description: "Tenant that owns this order."
      order_number:
        type: string
        source: order_number
        description: "Business-visible number within the tenant."
      status:
        type: enum
        source: status
        description: "Current order lifecycle state."
        values:
          pending:
            description: "Accepted but not yet paid."
            aliases: [awaiting_payment]
          paid:
            description: "Payment has been accepted."
    key:
      parts: [tenant_id, order_number]
    title: order_number
```

`key.parts` and `title` deliberately reference Property names. Physical
columns remain only in each Property's `source`, so a Key never introduces a
second ambiguous meaning for `source`.

## Link mapping

For a composite direct relationship, `source.pairs` is directional from the
declaring Object Type to the link target:

```yaml
links:
  customer:
    target: Customer
    cardinality: "N:1"
    description: "Customer that placed the order."
    source:
      pairs:
        - {source_property: tenant_id, target_property: tenant_id}
        - {source_property: customer_number, target_property: customer_number}
```

For a composite M:N relationship, `left` and `right` are ordered lists that
align with the source and target Objects' key parts:

```yaml
source:
  join_table: order_tag
  left: [order_tenant_id, order_number]
  right: [tag_tenant_id, tag_code]
```

The existing simple forms remain v1 compatibility syntax.

## Runtime semantics

- Query default projections include every key part as a normal Property.
- Joins compare every declared key/mapping pair.
- Deferred 1:N and M:N traversals match ordered key tuples rather than a
  scalar key.
- Write actions can receive a composite key object and expose its values to
  SQL as `:key_<property>` bindings. This does not change the Action schema.
- Drift checks validate key-part Properties and every new Link mapping column.

## Domain language

`Key` now means an ordered set of Property references that identifies one
A-Box instance. `Title` means the single Property used to identify that
instance in agent-facing context. A physical PostgreSQL column is never a
T-Box Key part directly in v2.
