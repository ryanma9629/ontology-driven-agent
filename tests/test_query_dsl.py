"""Tests for the query_abox JSON DSL schema (SPEC §6)."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pytest
from pydantic import ValidationError

from oda.abox.backends.relational.compiler import build_query
from oda.abox.query.dsl import Query
from oda.abox.query.errors import QueryError
from oda.abox.query.validation import validate_query_semantics
from oda.errors import repair_hint
from oda.tbox.loader import parse_tbox


def test_minimal_query_defaults() -> None:
    q = Query(select="Order")
    assert q.limit == 100
    assert q.offset == 0
    assert q.where == {}
    assert q.traverse == []
    assert q.project is None


def test_where_scalar_list_and_operator_forms() -> None:
    q = Query(
        select="Order",
        where={"status": "paid", "amount": [1, 2], "total_spend": {"$gt": 100}},
    )
    assert q.where["status"] == "paid"
    assert q.where["amount"] == [1, 2]
    assert q.where["total_spend"] == {"$gt": 100}


def test_typed_rule_template_scalars_remain_valid_query_values() -> None:
    zero_uuid = UUID(int=0)
    q = Query(
        select="Order",
        where={
            "amount": {"$gte": Decimal("12.50")},
            "as_of": date(2026, 8, 25),
            "observed_at": datetime(2026, 8, 25, 12, 30),
            "cutoff": time(12, 30),
            "owner_id": zero_uuid,
        },
    )

    assert q.where == {
        "amount": {"$gte": Decimal("12.50")},
        "as_of": date(2026, 8, 25),
        "observed_at": datetime(2026, 8, 25, 12, 30),
        "cutoff": time(12, 30),
        "owner_id": zero_uuid,
    }


def test_all_operators_accepted() -> None:
    Query(
        select="Order",
        where={
            "a": {
                "$eq": 1,
                "$ne": 2,
                "$gt": 3,
                "$lt": 4,
                "$gte": 5,
                "$lte": 6,
                "$in": [1, 2],
                "$not_in": [7, 8],
                "$contains": "x",
                "$is_null": True,
                "$not_null": False,
            }
        },
    )


def test_unknown_operator_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": {"$bad": 1}})


def test_in_requires_list() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": {"$in": 5}})


def test_empty_in_list_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": []})
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": {"$in": []}})


def test_empty_operator_map_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": {}})


def test_nested_value_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": [{"nested": 1}]})


def test_none_value_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a": None})


def test_bad_filter_path_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", where={"Status": "x"})
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a..b": 1})
    with pytest.raises(ValidationError):
        Query(select="Order", where={"a.": 1})


def test_traverse_select_not_supported_in_v1() -> None:
    with pytest.raises(ValidationError) as exc:
        Query(select="Order", traverse=[{"link": "customer", "select": "Customer"}])
    assert "not supported" in str(exc.value)


def test_traverse_link_name_snake_case() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", traverse=[{"link": "Customer"}])


def test_project_names_snake_case() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", project=["Amount"])


def test_query_abox_dotted_project_repair_hint_uses_traverse() -> None:
    hint = repair_hint(
        "query_abox",
        "validation_error",
        "project: Value error, project entry 'customer.full_name' must be snake_case",
    )

    assert hint is not None
    assert "direct properties" in hint
    assert "traverse" in hint
    assert '"link":"customer"' in hint


def test_query_abox_multi_hop_project_repair_hint_does_not_suggest_invalid_traverse() -> None:
    hint = repair_hint(
        "query_abox",
        "validation_error",
        "project: Value error, project entry 'track.album.title' must be snake_case",
    )

    assert hint is not None
    assert "one-level traverse" in hint
    assert '"project":["album.title"]' not in hint


def test_select_type_pascal_case() -> None:
    with pytest.raises(ValidationError):
        Query(select="order")


def test_limit_and_offset_bounds() -> None:
    assert Query(select="Order", limit=5, offset=10).offset == 10
    with pytest.raises(ValidationError):
        Query(select="Order", limit=0)
    with pytest.raises(ValidationError):
        Query(select="Order", limit=-1)
    with pytest.raises(ValidationError):
        Query(select="Order", offset=-1)


def test_order_by_direction() -> None:
    q = Query(select="Order", order_by=[{"property": "amount", "direction": "desc"}])
    assert q.order_by[0].direction == "desc"
    with pytest.raises(ValidationError):
        Query(select="Order", order_by=[{"property": "amount", "direction": "sideways"}])


def test_unknown_fields_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", selct="Order")  # typo


def test_backend_neutral_semantic_validator_is_shared_by_relational_compiler() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Order": {
                    "description": "An order.",
                    "source": "orders",
                    "key": {"parts": ["order_id"]},
                    "title": "order_id",
                    "properties": {
                        "order_id": {"type": "string", "description": "Identity."}
                    },
                }
            },
        }
    )
    query = Query(select="Order", where={"missing": "value"})

    for validate in (
        lambda: validate_query_semantics(tbox, query),
        lambda: build_query(tbox, query),
    ):
        with pytest.raises(QueryError, match="property 'missing' not found") as exc:
            validate()
        assert exc.value.code == "unknown_concept"


def test_relational_compiler_accepts_bare_typed_equality_values() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Observation": {
                    "description": "A typed observation.",
                    "source": "observations",
                    "key": {"parts": ["observation_id"]},
                    "title": "observation_id",
                    "properties": {
                        "observation_id": {"type": "uuid", "description": "Identity."},
                        "amount": {"type": "decimal", "description": "Amount."},
                        "as_of": {"type": "date", "description": "Date."},
                        "observed_at": {"type": "datetime", "description": "Date and time."},
                        "cutoff": {"type": "time", "description": "Time."},
                    },
                }
            },
        }
    )
    query = Query(
        select="Observation",
        where={
            "observation_id": UUID(int=0),
            "amount": Decimal("1.23"),
            "as_of": date(2026, 8, 25),
            "observed_at": datetime(2026, 8, 25, 12, 30),
            "cutoff": time(12, 30),
        },
    )

    compiled = build_query(tbox, query)

    params = compiled.statement.compile().params.values()
    assert UUID(int=0) in params
    assert Decimal("1.23") in params
    assert date(2026, 8, 25) in params
    assert datetime(2026, 8, 25, 12, 30) in params
    assert time(12, 30) in params


# -- aggregation (group_by / aggregate / having) -------------------------


def test_aggregate_query_parses() -> None:
    q = Query(
        select="Order",
        group_by=["customer.country"],
        aggregate=[
            {"function": "sum", "property": "amount"},
            {"function": "count"},
            {"function": "min", "property": "amount", "alias": "cheapest"},
        ],
        having={"sum_amount": {"$gt": 100}},
        order_by=[{"property": "sum_amount", "direction": "desc"}],
        limit=5,
    )
    assert q.aggregate[0].alias is None  # default alias used
    assert q.aggregate[2].alias == "cheapest"


def test_count_without_property_allowed() -> None:
    Query(select="Order", aggregate=[{"function": "count"}])


def test_non_count_function_requires_property() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", aggregate=[{"function": "sum"}])


def test_bad_function_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", aggregate=[{"function": "variance", "property": "amount"}])


def test_bad_aggregate_property_path() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", aggregate=[{"function": "sum", "property": "Total"}])


def test_aggregate_mode_forbids_project() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", group_by=["status"], aggregate=[{"function": "count"}], project=["status"])


def test_aggregate_mode_forbids_traverse() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            aggregate=[{"function": "count"}],
            traverse=[{"link": "customer"}],
        )


def test_duplicate_aggregate_aliases_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            aggregate=[
                {"function": "sum", "property": "amount"},
                {"function": "avg", "property": "amount", "alias": "sum_amount"},
            ],
        )


def test_having_key_must_be_aggregate_alias() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            aggregate=[{"function": "count"}],
            having={"nope": {"$gt": 1}},
        )


def test_having_without_aggregation_rejected() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", having={"status": "paid"})


def test_group_by_entries_must_be_paths() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", group_by=["Status"])


def test_date_bucket_group_by_parses() -> None:
    q = Query(
        select="Order",
        group_by=[
            {"date_bucket": {"property": "created_at", "grain": "month", "alias": "created_month"}}
        ],
        aggregate=[{"function": "sum", "property": "amount", "alias": "revenue"}],
    )

    assert q.group_by[0].date_bucket.property == "created_at"
    assert q.group_by[0].date_bucket.grain == "month"
    assert q.group_by[0].date_bucket.alias == "created_month"


def test_order_by_can_be_dotted_path() -> None:
    q = Query(select="Order", order_by=[{"property": "customer.country"}])
    assert q.order_by[0].property == "customer.country"


def test_aggregate_distinct_flag() -> None:
    q = Query(
        select="Order",
        group_by=["status"],
        aggregate=[{"function": "count", "property": "customer.name", "distinct": True}],
    )
    assert q.aggregate[0].distinct is True


def test_aggregate_distinct_requires_property() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", aggregate=[{"function": "count", "distinct": True}])


def test_default_alias_flattens_dotted_paths() -> None:
    q = Query(
        select="Order",
        group_by=["status"],
        aggregate=[{"function": "sum", "property": "customer.tier"}],
    )
    assert q.aggregate[0].effective_alias == "sum_customer_tier"


def test_median_function_parses() -> None:
    q = Query(select="Order", aggregate=[{"function": "median", "property": "amount"}])
    assert q.aggregate[0].function == "median"


def test_median_requires_property() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", aggregate=[{"function": "median"}])


def test_top_n_parses() -> None:
    q = Query(
        select="Order",
        group_by=["status", "customer.name"],
        aggregate=[{"function": "count"}],
        top_n={
            "partition_by": ["status"],
            "order_by": [{"property": "count", "direction": "desc"}],
            "per_group": 5,
        },
    )
    assert q.top_n.per_group == 5
    assert q.top_n.partition_by == ["status"]


def test_top_n_requires_aggregation() -> None:
    with pytest.raises(ValidationError):
        Query(select="Order", top_n={"partition_by": ["status"], "order_by": [{"property": "count"}], "per_group": 5})


def test_top_n_partition_must_be_group_key() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}],
            top_n={"partition_by": ["customer.name"], "order_by": [{"property": "count"}], "per_group": 5},
        )


def test_top_n_order_must_be_group_key_or_alias() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}],
            top_n={"partition_by": ["status"], "order_by": [{"property": "nope"}], "per_group": 5},
        )


def test_top_n_per_group_positive() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}],
            top_n={"partition_by": ["status"], "order_by": [{"property": "count"}], "per_group": 0},
        )


def test_top_n_requires_order() -> None:
    with pytest.raises(ValidationError):
        Query(
            select="Order",
            group_by=["status"],
            aggregate=[{"function": "count"}],
            top_n={"partition_by": ["status"], "per_group": 5},
        )
