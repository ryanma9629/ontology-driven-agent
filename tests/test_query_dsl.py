"""Tests for the query_ontology JSON DSL schema (SPEC §6)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ontoda.query.dsl import Query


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


def test_all_operators_accepted() -> None:
    Query(
        select="Order",
        where={
            "a": {"$eq": 1, "$ne": 2, "$gt": 3, "$lt": 4, "$gte": 5, "$lte": 6, "$in": [1, 2], "$contains": "x"}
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
