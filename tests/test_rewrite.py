"""Tests for the SQL rewrite engine (SPEC §6): DSL -> SQLAlchemy select.

Fixture T-Box exercises every mapping form: plain columns, JSON-path
properties, SQL-expression properties, FK links (both directions), M:N
join tables, raw-condition links, self-referential links, missing keys.
"""

from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy.dialects import postgresql

from oda.abox.query.dsl import Query
from oda.abox.query.errors import QueryError
from oda.abox.backends.relational.compiler import build_query
from oda.tbox.loader import parse_tbox

TBOX_RAW = {
    "object_types": {
        "Customer": {
            "description": "A buyer who places orders.",
            "source": "customers",
            "key": "id",
            "properties": {
                "name": {"type": "string", "source": "full_name", "description": "Display name."},
                "tier": {"type": "enum", "values": ["regular", "gold", "vip"], "source": "meta.tier", "description": "Customer tier."},
                "total_spend": {"type": "decimal", "source": "SUM(orders.total)", "description": "Total spend."},
            },
        },
        "Order": {
            "description": "A request for goods.",
            "source": "orders",
            "key": "id",
            "properties": {
                "amount": {"type": "decimal", "source": "total", "description": "Order amount."},
                "status": {"type": "enum", "values": ["pending", "paid", "shipped", "cancelled"], "description": "Order status."},
                "created_at": {"type": "datetime", "description": "Creation time."},
                "is_large": {"type": "boolean", "source": "total > 100", "description": "Whether the order is large."},
            },
            "links": {
                "customer": {
                    "target": "Customer",
                    "cardinality": "N:1",
                    "source": {"via": "customer_id"},
                    "description": "Who placed this order.",
                },
                "items": {
                    "target": "OrderItem",
                    "cardinality": "1:N",
                    "source": {"via": "order_id"},
                    "description": "Line items on this order.",
                },
                "tags": {
                    "target": "Tag",
                    "cardinality": "M:N",
                    "source": {"join_table": "order_tags", "left": "order_id", "right": "tag_id"},
                    "description": "Labels attached to this order.",
                },
                "org": {
                    "target": "Organization",
                    "cardinality": "N:1",
                    "source": {"condition": "{self}.org_id = {target}.id"},
                    "description": "Organization that owns this order.",
                },
            },
        },
        "OrderItem": {
            "description": "A line on an order.",
            "source": "order_items",
            "key": "id",
            "properties": {"qty": {"type": "int", "description": "Quantity."}},
        },
        "Tag": {
            "description": "A label.",
            "source": "tags",
            "key": "id",
            "properties": {"label": {"type": "string", "description": "Label."}},
        },
        "Organization": {
            "description": "An organization.",
            "source": "orgs",
            "key": "id",
            "properties": {"name": {"type": "string", "description": "Name."}},
            "links": {
                "owner": {
                    "target": "Organization",
                    "cardinality": "N:1",
                    "source": {"via": "parent_id"},
                    "description": "Parent organization.",
                }
            },
        },
        "Note": {
            "description": "A free-form note (no key declared).",
            "source": "notes",
            "properties": {"text": {"type": "string", "description": "Text."}},
        },
        "Derived": {
            "description": "Inline query source, must be rejected in v1.",
            "source": "SELECT * FROM orders WHERE active",
            "properties": {"amount": {"type": "decimal", "description": "Amount."}},
        },
        "MetricSnapshot": {
            "description": "A periodic metric observed for one business entity.",
            "source": "snapshots",
            "key": "id",
            "properties": {
                "entity_id": {"type": "string", "description": "Business entity id."},
                "snapshot_date": {"type": "date", "description": "Snapshot date."},
                "aum": {"type": "decimal", "description": "AUM balance."},
            },
        },
    }
}


V2_TBOX_RAW = {
    "version": 2,
    "object_types": {
        "Customer": {
            "description": "A buyer.",
            "source": "customers",
            "properties": {
                "tenant_id": {"type": "uuid", "description": "Tenant."},
                "customer_number": {"type": "string", "description": "Business number."},
                "name": {"type": "string", "description": "Display name."},
            },
            "key": {"parts": ["tenant_id", "customer_number"]},
            "title": "name",
        },
        "Order": {
            "description": "An order.",
            "source": "orders",
            "properties": {
                "tenant_id": {"type": "uuid", "description": "Tenant."},
                "order_number": {"type": "string", "description": "Business number."},
                "customer_number": {"type": "string", "description": "Buyer number."},
                "label": {"type": "string", "description": "Display label."},
            },
            "key": {"parts": ["tenant_id", "order_number"]},
            "title": "label",
            "links": {
                "customer": {
                    "target": "Customer",
                    "cardinality": "N:1",
                    "description": "Buyer that placed the order.",
                    "source": {
                        "pairs": [
                            {"source_property": "tenant_id", "target_property": "tenant_id"},
                            {
                                "source_property": "customer_number",
                                "target_property": "customer_number",
                            },
                        ]
                    },
                },
                "tags": {
                    "target": "Tag",
                    "cardinality": "M:N",
                    "description": "Labels attached to the order.",
                    "source": {
                        "join_table": "order_tags",
                        "left": ["order_tenant_id", "order_number"],
                        "right": ["tag_tenant_id", "tag_code"],
                    },
                },
                "lines": {
                    "target": "OrderLine",
                    "cardinality": "1:N",
                    "description": "Line items on the order.",
                    "source": {
                        "pairs": [
                            {"source_property": "tenant_id", "target_property": "tenant_id"},
                            {"source_property": "order_number", "target_property": "order_number"},
                        ]
                    },
                },
            },
        },
        "Tag": {
            "description": "A label.",
            "source": "tags",
            "properties": {
                "tenant_id": {"type": "uuid", "description": "Tenant."},
                "code": {"type": "string", "description": "Label code."},
                "label": {"type": "string", "description": "Display label."},
            },
            "key": {"parts": ["tenant_id", "code"]},
            "title": "label",
        },
        "OrderLine": {
            "description": "A line on an order.",
            "source": "order_lines",
            "properties": {
                "tenant_id": {"type": "uuid", "description": "Tenant."},
                "order_number": {"type": "string", "description": "Parent order number."},
                "line_number": {"type": "int", "description": "Line position."},
                "amount": {"type": "decimal", "description": "Line amount."},
            },
            "key": {"parts": ["tenant_id", "order_number", "line_number"]},
            "title": "line_number",
        },
    },
}


@pytest.fixture(scope="module")
def tbox():
    return parse_tbox(TBOX_RAW)


@pytest.fixture(scope="module")
def v2_tbox():
    return parse_tbox(V2_TBOX_RAW)


def sql(cq) -> str:
    # Compile for the target dialect (PostgreSQL) with literal binds so
    # tests assert the real SQL text, not bound-parameter placeholders.
    return str(cq.statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


def test_v2_composite_link_compiles_every_property_pair(v2_tbox) -> None:
    compiled = build_query(v2_tbox, Query(select="Order", where={"customer.name": "Acme"}))
    text = sql(compiled)
    assert "orders.tenant_id = customers.tenant_id" in text
    assert "orders.customer_number = customers.customer_number" in text


def test_compare_between_compiles_delta_and_compare_filter(tbox) -> None:
    compiled = build_query(
        tbox,
        Query.model_validate(
            {
                "select": "MetricSnapshot",
                "compare": {
                    "entity": "entity_id",
                    "time": "snapshot_date",
                    "metric": "aum",
                    "mode": "between",
                    "from": "2025-07-31",
                    "to": "2026-06-30",
                    "start_alias": "aum_start",
                    "end_alias": "aum_end",
                    "delta_alias": "aum_delta",
                    "delta_rate_alias": "aum_delta_rate",
                },
                "where_compare": {"aum_delta": {"$lt": 0}},
                "order_by": [{"property": "aum_delta", "direction": "asc"}],
                "limit": 5,
            }
        ),
    )

    text = sql(compiled)
    assert "GROUP BY snapshots.entity_id" in text
    assert "FILTER (WHERE snapshots.snapshot_date = '2025-07-31')" in text
    assert "FILTER (WHERE snapshots.snapshot_date = '2026-06-30')" in text
    assert "HAVING" in text
    assert "< 0" in text
    assert [column.path for column in compiled.output_columns] == [
        "entity_id",
        "aum_start",
        "aum_end",
        "aum_delta",
        "aum_delta_rate",
    ]


def test_compare_previous_period_compiles_lag_window(tbox) -> None:
    compiled = build_query(
        tbox,
        Query.model_validate(
            {
                "select": "MetricSnapshot",
                "compare": {
                    "entity": "entity_id",
                    "time": "snapshot_date",
                    "metric": "aum",
                    "mode": "previous_period",
                    "previous_alias": "previous_aum",
                    "current_alias": "current_aum",
                    "delta_alias": "aum_delta",
                },
                "where_compare": {"aum_delta": {"$lt": 0}},
                "order_by": [{"property": "snapshot_date", "direction": "desc"}],
                "limit": 5,
            }
        ),
    )

    text = sql(compiled)
    assert "lag(snapshots.aum) OVER (PARTITION BY snapshots.entity_id ORDER BY snapshots.snapshot_date)" in text
    assert "anon_1.__previous IS NOT NULL" in text
    assert "anon_1.__current - anon_1.__previous < 0" in text
    assert [column.path for column in compiled.output_columns] == [
        "entity_id",
        "snapshot_date",
        "previous_aum",
        "current_aum",
        "aum_delta",
        "delta_rate",
    ]


def test_v2_composite_many_to_many_link_joins_every_key_part(v2_tbox) -> None:
    compiled = build_query(v2_tbox, Query(select="Order", where={"tags.label": "urgent"}))
    text = sql(compiled)
    assert "orders.tenant_id = order_tags.order_tenant_id" in text
    assert "orders.order_number = order_tags.order_number" in text
    assert "order_tags.tag_tenant_id = tags.tenant_id" in text
    assert "order_tags.tag_code = tags.code" in text


def test_v2_deferred_traverse_matches_by_all_source_properties(v2_tbox) -> None:
    compiled = build_query(v2_tbox, Query(select="Order", traverse=[{"link": "lines"}]))
    assert compiled.key_paths == ["tenant_id", "order_number"]
    assert compiled.traverse_plans[0].base_paths == ["tenant_id", "order_number"]
    assert compiled.traverse_plans[0].group_key_count == 2


def test_select_default_projection(tbox) -> None:
    cq = build_query(tbox, Query(select="Order"))
    s = sql(cq)
    assert "FROM orders" in s
    assert "orders.id" in s and "orders.total" in s and "orders.status" in s
    assert [c.path for c in cq.output_columns] == ["id", "amount", "status", "created_at", "is_large"]
    assert cq.truncated is False
    assert cq.effective_limit == 100


def test_default_key_is_id(tbox) -> None:
    cq = build_query(tbox, Query(select="Note"))
    assert "notes.id" in sql(cq)
    assert [c.path for c in cq.output_columns] == ["id", "text"]


def test_where_equality(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"status": "paid"}))
    assert "orders.status =" in sql(cq)


def test_where_boolean_expression_property_is_parenthesized(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"is_large": True}))
    text = sql(cq)
    assert "(orders.total > 100) = true" in text
    assert "orders.total > 100 = true" not in text


def test_where_on_key_column(tbox) -> None:
    # the key is not a declared property, but filtering by it must work
    cq = build_query(tbox, Query(select="Order", where={"id": 7}))
    assert "orders.id =" in sql(cq)


def test_where_in_list(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"status": ["paid", "shipped"]}))
    assert "orders.status IN" in sql(cq)


def test_where_operator_map_combined_with_and(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"amount": {"$gt": 100, "$lte": 500}}))
    s = sql(cq)
    assert "orders.total >" in s
    assert "orders.total <=" in s


def test_where_datetime_coerces_iso_date_strings_to_timestamp_parameters(tbox) -> None:
    """A datetime range must reach PostgreSQL as timestamps, not VARCHAR values."""
    compiled = build_query(
        tbox,
        Query(select="Order", where={"created_at": {"$gte": "2021-01-01", "$lt": "2022-01-01"}}),
    ).statement.compile(dialect=postgresql.dialect())

    timestamp_values = {value for value in compiled.params.values() if isinstance(value, datetime)}
    assert timestamp_values == {datetime(2021, 1, 1), datetime(2022, 1, 1)}


def test_where_datetime_in_list_coerces_iso_date_strings_to_timestamp_parameters(tbox) -> None:
    compiled = build_query(
        tbox,
        Query(select="Order", where={"created_at": ["2021-01-01", "2022-01-01"]}),
    ).statement.compile(dialect=postgresql.dialect())

    timestamp_list = next(value for value in compiled.params.values() if isinstance(value, list))
    assert timestamp_list == [datetime(2021, 1, 1), datetime(2022, 1, 1)]


def test_where_datetime_rejects_non_iso_value_before_database_execution(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"created_at": {"$gte": "next Tuesday"}}))

    assert exc.value.code == "validation_error"


def test_where_contains_is_ilike(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"status": {"$contains": "paid"}}))
    assert "ILIKE" in sql(cq)


def test_where_null_operators_compile_to_is_null(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"status": {"$is_null": True}}))
    assert "orders.status IS NULL" in sql(cq)

    cq = build_query(tbox, Query(select="Order", where={"status": {"$not_null": True}}))
    assert "orders.status IS NOT NULL" in sql(cq)


def test_where_link_path_joins_target(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"customer.name": "Acme"}))
    s = sql(cq)
    assert "JOIN customers ON orders.customer_id = customers.id" in s
    assert "customers.full_name =" in s


def test_where_jsonpath_property(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"customer.tier": "gold"}))
    s = sql(cq)
    assert "jsonb_extract_path_text(customers.meta, 'tier')" in s


def test_one_to_many_fk_on_target_side(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"items.qty": 5}))
    assert "JOIN order_items ON orders.id = order_items.order_id" in sql(cq)


def test_many_to_many_join_table(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"tags.label": "urgent"}))
    s = sql(cq)
    assert "JOIN order_tags ON orders.id = order_tags.order_id" in s
    assert "JOIN tags ON order_tags.tag_id = tags.id" in s
    assert "tags.label =" in s


def test_condition_link_substitutes_aliases(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"org.name": "Acme"}))
    assert "JOIN orgs ON orders.org_id = orgs.id" in sql(cq)


def test_schema_qualified_sources_compile_as_schema_tables() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "domains": {"marketing": "Marketing strategy execution and evaluation."},
            "object_types": {
                "MarketingStrategy": {
                    "description": "A marketing strategy.",
                    "domain": "marketing",
                    "source": "icbc_marketing.strategies",
                    "key": {"parts": ["strategy_id"]},
                    "title": "strategy_name",
                    "properties": {
                        "strategy_id": {"type": "string", "description": "Stable strategy identity."},
                        "strategy_name": {"type": "string", "description": "Strategy display name."},
                        "channel_id": {"type": "string", "description": "Channel identity."},
                        "scene_id": {"type": "string", "description": "Scene identity."},
                    },
                    "links": {
                        "channel_scene": {
                            "target": "ChannelScene",
                            "cardinality": "N:1",
                            "description": "The channel scene used by this strategy.",
                            "source": {
                                "pairs": [
                                    {"source_property": "channel_id", "target_property": "channel_id"},
                                    {"source_property": "scene_id", "target_property": "scene_id"},
                                ]
                            },
                        }
                    },
                },
                "ChannelScene": {
                    "description": "A channel scene.",
                    "domain": "marketing",
                    "source": "icbc_marketing.channels",
                    "key": {"parts": ["channel_id", "scene_id"]},
                    "title": "scene_name",
                    "properties": {
                        "channel_id": {"type": "string", "description": "Channel identity."},
                        "scene_id": {"type": "string", "description": "Scene identity."},
                        "scene_name": {"type": "string", "description": "Scene display name."},
                    },
                },
            },
        }
    )

    cq = build_query(
        tbox,
        Query(select="MarketingStrategy", where={"channel_scene.scene_name": "Welcome"}),
    )

    text = sql(cq)
    assert 'FROM icbc_marketing.strategies' in text
    assert 'JOIN icbc_marketing.channels' in text
    assert '"icbc_marketing.strategies"' not in text
    assert '"icbc_marketing.channels"' not in text
    assert "strategies.channel_id = channels.channel_id" in text
    assert "strategies.scene_id = channels.scene_id" in text


def test_expression_property_qualifies_column_with_same_property_name_in_join() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "domains": {"marketing": "Marketing strategy and audience setup."},
            "object_types": {
                "MarketingStrategy": {
                    "description": "A marketing strategy.",
                    "domain": "marketing",
                    "source": "icbc_marketing.strategies",
                    "key": {"parts": ["strategy_id"]},
                    "title": "strategy_id",
                    "properties": {
                        "strategy_id": {"type": "string", "description": "Strategy identity."},
                        "control_group_id": {"type": "string", "description": "Control group identity."},
                        "treatment_group_ids": {
                            "type": "string",
                            "source": "array_to_string(treatment_group_ids, ',')",
                            "description": "Treatment group identifiers.",
                        },
                    },
                    "links": {
                        "customer_segment": {
                            "target": "CustomerSegment",
                            "cardinality": "N:1",
                            "description": "Audience segment used by this strategy.",
                            "source": {
                                "condition": "({self}.treatment_group_ids && {target}.treatment_group_ids OR {self}.control_group_id = {target}.control_group_id)"
                            },
                        }
                    },
                },
                "CustomerSegment": {
                    "description": "A customer audience segment.",
                    "domain": "marketing",
                    "source": "icbc_marketing.customer_segments",
                    "key": {"parts": ["segment_id"]},
                    "title": "segment_id",
                    "properties": {
                        "segment_id": {"type": "string", "description": "Segment identity."},
                        "control_group_id": {"type": "string", "description": "Control group identity."},
                        "treatment_group_ids": {
                            "type": "string",
                            "source": "array_to_string(treatment_group_ids, ',')",
                            "description": "Treatment group identifiers.",
                        },
                    },
                },
            },
        }
    )

    cq = build_query(
        tbox,
        Query(
            select="MarketingStrategy",
            where={"strategy_id": "88881750398643889"},
            traverse=[{"link": "customer_segment"}],
        ),
    )

    text = sql(cq)
    assert "array_to_string(strategies.treatment_group_ids, ',')" in text
    assert "array_to_string(customer_segments.treatment_group_ids, ',')" in text
    assert "array_to_string(treatment_group_ids, ',')" not in text


def test_expression_property_qualifies_physical_column_with_different_property_name_in_join() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "BalanceSnapshot": {
                    "description": "A dated balance snapshot.",
                    "source": "balance_snapshots",
                    "key": {"parts": ["snapshot_id"]},
                    "title": "snapshot_id",
                    "properties": {
                        "snapshot_id": {"type": "string", "description": "Identity."},
                        "customer_id": {"type": "string", "description": "Customer identity."},
                        "data_date": {
                            "type": "date",
                            "source": "to_date(dt, 'YYYYMMDD')",
                            "description": "Snapshot date.",
                        },
                        "account_id": {
                            "type": "string",
                            "source": "hold_acct_id::text",
                            "description": "Cast account identity.",
                        },
                    },
                    "links": {
                        "customer": {
                            "target": "Customer",
                            "cardinality": "N:1",
                            "description": "Snapshot owner.",
                            "source": {"via": "customer_id"},
                        }
                    },
                },
                "Customer": {
                    "description": "A customer profile.",
                    "source": "customers",
                    "key": {"parts": ["customer_id"]},
                    "title": "customer_id",
                    "properties": {
                        "customer_id": {"type": "string", "description": "Identity."},
                        "dt": {"type": "string", "description": "Profile date source."},
                        "region": {"type": "string", "description": "Region."},
                    },
                },
            },
        }
    )

    compiled = build_query(
        tbox,
        Query(
            select="BalanceSnapshot",
            where={"data_date": "2026-06-30", "customer.region": "north"},
        ),
    )

    text = sql(compiled)
    assert "to_date(balance_snapshots.dt, 'YYYYMMDD')" in text
    assert "to_date(dt, 'YYYYMMDD')" not in text
    assert "balance_snapshots.hold_acct_id::text" in text


def test_project_subset(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", project=["amount"]))
    assert "orders.total" in sql(cq)
    assert "orders.status" not in sql(cq)
    assert [c.path for c in cq.output_columns] == ["amount"]


def test_traverse_projects_linked_properties(tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Order", project=["amount"], traverse=[{"link": "customer", "project": ["name"]}]),
    )
    s = sql(cq)
    assert "JOIN customers ON orders.customer_id = customers.id" in s
    assert "customers.full_name" in s
    assert [c.path for c in cq.output_columns] == ["amount", "customer.name"]


def test_traverse_default_project(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", traverse=[{"link": "customer"}]))
    assert [c.path for c in cq.output_columns][5:] == [
        "customer.id",
        "customer.name",
        "customer.tier",
        "customer.total_spend",
    ]


def test_join_reused_between_where_and_traverse(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            where={"customer.name": "Acme"},
            traverse=[{"link": "customer", "project": ["name"]}],
        ),
    )
    assert sql(cq).count("JOIN customers") == 1


def test_order_by_and_paging(tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Order", order_by=[{"property": "amount", "direction": "desc"}], limit=20, offset=10),
    )
    s = sql(cq)
    assert "ORDER BY orders.total DESC" in s
    assert "LIMIT 20 OFFSET 10" in s


def test_limit_capped_at_100(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", limit=500))
    assert cq.effective_limit == 100
    assert cq.truncated is True
    assert "LIMIT 100" in sql(cq)


def test_static_query_budgets_reject_expensive_shapes(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", offset=11), max_offset=10)
    assert exc.value.code == "query_too_expensive"


def test_offset_budget_error_identifies_the_budget(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", offset=11), max_offset=10)

    assert exc.value.details == {"budget": "max_offset"}

    with pytest.raises(QueryError) as exc:
        build_query(
            tbox,
            Query(select="Order", project=["id", "amount"]),
            max_projection_columns=1,
        )
    assert exc.value.code == "query_too_expensive"

    with pytest.raises(QueryError) as exc:
        build_query(
            tbox,
            Query(
                select="Order",
                traverse=[
                    {"link": "customer", "project": ["name"]},
                    {"link": "items", "project": ["qty"]},
                ],
            ),
            max_traverse_links=1,
        )
    assert exc.value.code == "query_too_expensive"


def test_unknown_select_type(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Nope"))
    assert exc.value.code == "unknown_concept"


def test_unknown_where_property(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"nope": 1}))
    assert exc.value.code == "unknown_concept"


def test_unknown_link_in_path(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"nope.x": 1}))
    assert exc.value.code == "unknown_concept"


def test_filtering_directly_on_link_rejected(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"customer": "x"}))
    assert exc.value.code == "validation_error"


def test_relationship_empty_filter_compiles_to_not_exists(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"items": {"$empty": True}}))
    s = sql(cq)
    assert "WHERE NOT (EXISTS" in s
    assert "FROM order_items" in s
    assert "orders.id = order_items.order_id" in s


def test_relationship_exists_filter_compiles_to_exists(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"tags": {"$exists": True}}))
    s = sql(cq)
    assert "WHERE EXISTS" in s
    assert "FROM order_tags JOIN tags" in s
    assert "orders.id = order_tags.order_id" in s


def test_unknown_project_property(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", project=["nope"]))
    assert exc.value.code == "unknown_concept"


def test_unknown_traverse_link(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", traverse=[{"link": "nope"}]))
    assert exc.value.code == "unknown_concept"


def test_traverse_one_to_many_is_deferred(tbox) -> None:
    # 1:N traverse is executed as a follow-up query (N+1), not an inline join
    cq = build_query(
        tbox,
        Query(select="Order", where={"id": 7}, traverse=[{"link": "items", "project": ["qty"]}]),
    )
    assert [p.link_name for p in cq.traverse_plans] == ["items"]
    assert cq.traverse_plans[0].cardinality == "1:N"
    # the base key is recorded for N+1 matching (already in default projection)
    assert cq.key_path == "id"


def test_traverse_many_to_many_is_deferred(tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Order", where={"id": 7}, traverse=[{"link": "tags", "project": ["label"]}]),
    )
    assert [p.link_name for p in cq.traverse_plans] == ["tags"]
    assert cq.traverse_plans[0].cardinality == "M:N"


def test_numeric_filter_rejects_string(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"amount": "abc"}))
    assert exc.value.code == "validation_error"


def test_self_referential_chain_within_depth(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"org.owner.owner.name": "x"}))
    s = sql(cq)
    assert "orgs_1" in s  # second orgs table is aliased
    assert "orgs_2" in s  # third orgs table is aliased


def test_chain_beyond_max_depth_is_too_expensive(tbox) -> None:
    # max depth is 4; a 5-link chain is too expensive
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", where={"org.owner.owner.owner.owner.name": "x"}))
    assert exc.value.code == "query_too_expensive"


def test_four_link_chain_is_allowed(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", where={"org.owner.owner.owner.name": "x"}))
    assert "orgs_3" in sql(cq)  # 4th orgs table aliased


def test_inline_query_source_rejected_with_view_hint(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Derived"))
    assert exc.value.code == "validation_error"
    assert "view" in exc.value.message


# -- aggregation (group_by / aggregate / having) -------------------------


def test_aggregate_group_by_sum_with_order(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["customer.tier"],
            aggregate=[{"function": "sum", "property": "amount"}],
            order_by=[{"property": "sum_amount", "direction": "desc"}],
        ),
    )
    s = sql(cq)
    assert "GROUP BY jsonb_extract_path_text(customers.meta, 'tier')" in s
    assert "sum(orders.total)" in s
    assert "ORDER BY sum(orders.total) DESC" in s
    assert [c.path for c in cq.output_columns] == ["customer.tier", "sum_amount"]
    assert cq.flat is True


def test_aggregate_date_bucket_group_by(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=[
                {
                    "date_bucket": {
                        "property": "created_at",
                        "grain": "month",
                        "alias": "created_month",
                    }
                }
            ],
            aggregate=[{"function": "sum", "property": "amount", "alias": "revenue"}],
            order_by=[{"property": "created_month"}],
        ),
    )
    s = sql(cq)
    assert "date_trunc('month', orders.created_at)" in s
    assert "GROUP BY date_trunc('month', orders.created_at)" in s
    assert "ORDER BY date_trunc('month', orders.created_at) ASC" in s
    assert [c.path for c in cq.output_columns] == ["created_month", "revenue"]


def test_aggregate_count_star_without_group_by(tbox) -> None:
    cq = build_query(tbox, Query(select="Order", aggregate=[{"function": "count"}]))
    assert "count(*) AS o0" in sql(cq)
    assert [c.path for c in cq.output_columns] == ["count"]


def test_aggregate_having(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}, {"function": "sum", "property": "amount"}],
            having={"sum_amount": {"$gt": 100}},
        ),
    )
    s = sql(cq)
    assert "GROUP BY orders.status" in s
    assert "HAVING sum(orders.total) >" in s


def test_aggregate_where_filters_before_grouping(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            where={"status": "paid"},
            group_by=["status"],
            aggregate=[{"function": "count"}],
        ),
    )
    s = sql(cq)
    assert "WHERE orders.status =" in s
    assert "GROUP BY orders.status" in s


def test_aggregate_order_by_group_key(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["customer.tier"],
            aggregate=[{"function": "count"}],
            order_by=[{"property": "customer.tier"}],
        ),
    )
    assert "ORDER BY jsonb_extract_path_text(customers.meta, 'tier') ASC" in sql(cq)


def test_aggregate_limit_and_cap(tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Order", group_by=["status"], aggregate=[{"function": "count"}], limit=5),
    )
    assert "LIMIT 5" in sql(cq)


def test_aggregate_unknown_group_path(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(tbox, Query(select="Order", group_by=["nope"], aggregate=[{"function": "count"}]))
    assert exc.value.code == "unknown_concept"


def test_aggregate_unknown_order_target(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(
            tbox,
            Query(
                select="Order",
                group_by=["status"],
                aggregate=[{"function": "count"}],
                order_by=[{"property": "nope"}],
            ),
        )
    assert exc.value.code == "validation_error"


def test_aggregate_sum_requires_numeric_property(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(
            tbox,
            Query(
                select="Order",
                group_by=["status"],
                aggregate=[{"function": "sum", "property": "status"}],
            ),
        )
    assert exc.value.code == "validation_error"


def test_aggregate_min_max_allow_any_type(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "min", "property": "status"}],
        ),
    )
    assert "min(orders.status)" in sql(cq)


def test_aggregate_group_by_link_itself_rejected(tbox) -> None:
    with pytest.raises(QueryError) as exc:
        build_query(
            tbox,
            Query(select="Order", group_by=["customer"], aggregate=[{"function": "count"}]),
        )
    assert exc.value.code == "validation_error"


def test_aggregate_count_distinct(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count", "property": "customer.name", "distinct": True}],
        ),
    )
    assert "count(DISTINCT customers.full_name)" in sql(cq)


def test_deferred_traverse_synthesizes_internal_key_when_not_projected(tbox) -> None:
    cq = build_query(
        tbox,
        Query(select="Order", project=["amount"], traverse=[{"link": "items", "project": ["qty"]}]),
    )
    assert cq.key_path == "id"
    assert any(c.internal for c in cq.output_columns)  # id not projected -> internal


def test_aggregate_median(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "median", "property": "amount"}],
        ),
    )
    assert "percentile_cont(0.5) WITHIN GROUP (ORDER BY orders.total)" in sql(cq)


def test_top_n_builds_window_query(tbox) -> None:
    cq = build_query(
        tbox,
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}],
            top_n={
                "partition_by": ["status"],
                "order_by": [{"property": "count", "direction": "desc"}],
                "per_group": 5,
            },
        ),
    )
    s = sql(cq)
    assert "row_number() OVER (PARTITION BY orders.status" in s
    assert "GROUP BY orders.status" in s
    assert "count(*) " in s
