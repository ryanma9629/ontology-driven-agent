"""Tests for plan_query: grounded intent -> validated candidate DSLs."""

from __future__ import annotations

import pytest

from oda.errors import OdaError
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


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
    from oda.abox.query.dsl import Query

    for c in result["candidates"]:
        Query.model_validate(c["dsl"])  # must not raise


def test_service_delegates_plan_query_to_query_planner(service, monkeypatch) -> None:
    class Planner:
        def plan(self, intent, hints=None):
            return {"candidates": [{"intent": intent, "hints": hints}]}

    monkeypatch.setattr(service, "_planner", Planner(), raising=False)

    assert service.plan_query("count customers", {"concepts": ["Customer"]}) == {
        "candidates": [{"intent": "count customers", "hints": {"concepts": ["Customer"]}}]
    }


def test_plan_query_compiles_dependent_multi_hop_aggregate_workflow(service) -> None:
    result = service.plan_query(
        "best-selling item, then buyer geography",
        {
            "workflow": [
                {
                    "id": "winner",
                    "concepts": ["InvoiceLine"],
                    "group_by": ["track.album.title"],
                    "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
                    "order_by": [{"property": "sold", "direction": "desc"}],
                    "limit": 1,
                },
                {
                    "id": "buyers",
                    "concepts": ["InvoiceLine"],
                    "depends_on": ["winner"],
                    "bindings": [{
                        "from_step": "winner",
                        "from_path": "track.album.title",
                        "to_filter": "track.album.title",
                    }],
                    "group_by": ["invoice.customer.country"],
                    "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
                    "order_by": [{"property": "sold", "direction": "desc"}],
                    "limit": 5,
                },
            ]
        },
    )
    workflow = result["workflow"]["steps"]
    assert workflow[0]["dsl"]["group_by"] == ["track.album.title"]
    assert workflow[0]["dsl"]["traverse"] == []
    assert workflow[1]["depends_on"] == ["winner"]
    assert workflow[1]["bindings"][0]["to_filter"] == "track.album.title"
    assert service.query(workflow[0]["dsl"])["items"]


def test_plan_query_rejects_unknown_workflow_dependency(service) -> None:
    result = service.plan_query(
        "x",
        {"workflow": [{"id": "second", "concepts": ["Invoice"], "depends_on": ["missing"]}]},
    )
    assert "cannot_plan" in result
    assert "missing" in result["cannot_plan"]["reason"]
