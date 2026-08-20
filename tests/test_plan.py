"""Tests for plan_query: grounded intent -> validated candidate DSLs."""

from __future__ import annotations

import pytest

from ontoda.errors import OntodaError
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def service(engine):
    return OntodaService(load_tbox("examples/chinook.yaml"), engine)


def test_plan_query_grounds_explicit_hints(service) -> None:
    result = service.plan_query(
        "top countries by spend",
        {
            "concepts": ["Invoice"],
            "group_by": ["customer.country"],
            "aggregate": [{"function": "sum", "property": "total"}],
            "order_by": [{"property": "sum_total", "direction": "desc"}],
        },
    )
    assert "candidates" in result
    first = result["candidates"][0]
    assert first["dsl"]["select"] == "Invoice"
    assert first["dsl"]["group_by"] == ["customer.country"]
    assert first["dsl"]["aggregate"][0]["function"] == "sum"
    assert first["confidence"] >= 0.8
    # every candidate is executable
    items = service.query(first["dsl"])["items"]
    assert items


def test_plan_query_finds_path_between_two_concepts(service) -> None:
    result = service.plan_query("customer genre", {"concepts": ["Customer", "Genre"]})
    assert "candidates" in result
    rationale = result["candidates"][0]["rationale"]
    assert "Customer" in rationale and "Genre" in rationale


def test_plan_query_defaults_to_count(service) -> None:
    result = service.plan_query("x", {"concepts": ["Invoice"], "group_by": ["billing_country"]})
    assert result["candidates"][0]["dsl"]["aggregate"][0]["function"] == "count"


def test_plan_query_recalls_concepts_from_intent(service) -> None:
    result = service.plan_query("customer invoice spend")
    assert "candidates" in result


def test_plan_query_unknown_concept(service) -> None:
    result = service.plan_query("x", {"concepts": ["Nope"]})
    assert "cannot_plan" in result
    assert "Nope" in result["cannot_plan"]["reason"]


def test_plan_query_invalid_property(service) -> None:
    result = service.plan_query("x", {"concepts": ["Invoice"], "group_by": ["no_such_field"]})
    assert "cannot_plan" in result


def test_plan_query_all_candidates_are_valid_dsl(service) -> None:
    result = service.plan_query(
        "customer genre spend",
        {"concepts": ["InvoiceLine"], "group_by": ["track.genre.name"]},
    )
    from ontoda.query.dsl import Query

    for c in result["candidates"]:
        Query.model_validate(c["dsl"])  # must not raise
