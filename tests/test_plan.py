"""Tests for plan_abox_query: grounded intent -> validated candidate DSLs."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from oda.errors import OdaError
from oda.application.service import OdaService
from oda.context.plan import PlanHints
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


def test_plan_abox_query_grounds_explicit_hints(service) -> None:
    result = service.plan_abox_query(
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


def test_plan_abox_query_requires_structured_query_hints_for_two_concepts(service) -> None:
    result = service.plan_abox_query("customer genre", {"concepts": ["Customer", "Genre"]})
    assert result["cannot_plan"]["code"] == "insufficient_hints"
    assert "group_by" in result["cannot_plan"]["suggestion"]


def test_plan_abox_query_defaults_to_count(service) -> None:
    result = service.plan_abox_query("x", {"concepts": ["Invoice"], "group_by": ["billing_country"]})
    assert result["candidates"][0]["dsl"]["aggregate"][0]["function"] == "count"


def test_plan_hints_accept_having() -> None:
    hints = {
        "concepts": ["Customer"],
        "group_by": ["country"],
        "aggregate": [{"function": "count", "alias": "customer_count"}],
        "having": {"customer_count": {"$eq": 1}},
        "order_by": [{"property": "country", "direction": "asc"}],
    }

    assert PlanHints.model_validate(hints).having == {"customer_count": {"$eq": 1}}


def test_plan_abox_query_compiles_having_hint_into_query_dsl(service) -> None:
    hints = {
        "concepts": ["Customer"],
        "group_by": ["country"],
        "aggregate": [{"function": "count", "alias": "customer_count"}],
        "having": {"customer_count": {"$eq": 1}},
        "order_by": [{"property": "country", "direction": "asc"}],
    }

    result = service.plan_abox_query("countries with exactly one customer", hints)

    dsl = result["candidates"][0]["dsl"]
    assert dsl["having"] == {"customer_count": {"$eq": 1}}
    assert len(service.query(dsl)["items"]) == 15


def test_plan_abox_query_does_not_infer_sales_templates_from_keywords(service) -> None:
    result = service.plan_abox_query(
        "Which music genre sold the most units?",
        {"concepts": ["InvoiceLine"]},
    )

    assert result["cannot_plan"]["code"] == "insufficient_hints"


def test_plan_abox_query_compiles_explicit_multi_hop_aggregate(service) -> None:
    result = service.plan_abox_query(
        "Which music genre sold the most units?",
        {
            "concepts": ["InvoiceLine"],
            "group_by": ["track.genre.name"],
            "aggregate": [{"function": "sum", "property": "quantity", "alias": "units"}],
            "order_by": [{"property": "units", "direction": "desc"}],
            "limit": 1,
        },
    )

    dsl = result["candidates"][0]["dsl"]
    assert dsl["select"] == "InvoiceLine"
    assert dsl["group_by"] == ["track.genre.name"]
    assert dsl["aggregate"] == [{"function": "sum", "property": "quantity", "alias": "units"}]
    assert dsl["order_by"] == [{"property": "units", "direction": "desc"}]
    assert service.query(dsl)["items"]


def test_plan_abox_query_does_not_infer_count_by_dimension_from_keywords(service) -> None:
    result = service.plan_abox_query(
        "How many customers are in each country?",
        {"concepts": ["Customer"]},
    )

    assert result["cannot_plan"]["code"] == "insufficient_hints"


def test_plan_abox_query_does_not_infer_empty_relationship_from_keywords(service) -> None:
    result = service.plan_abox_query(
        "Which tracks were never purchased?",
        {"concepts": ["Track"]},
    )

    assert result["cannot_plan"]["code"] == "insufficient_hints"


def test_plan_abox_query_compiles_explicit_empty_relationship_filter(service) -> None:
    result = service.plan_abox_query(
        "Which tracks have no invoice lines?",
        {"concepts": ["Track"], "where": {"invoice_lines": {"$empty": True}}, "limit": 20},
    )

    dsl = result["candidates"][0]["dsl"]
    assert dsl["select"] == "Track"
    assert dsl["where"] == {"invoice_lines": {"$empty": True}}
    service.query(dsl)


def test_plan_hints_reject_legacy_filter_field() -> None:
    with pytest.raises(ValidationError, match="filter"):
        PlanHints.model_validate(
            {"concepts": ["Track"], "filter": {"invoice_lines": {"$empty": True}}}
        )

    with pytest.raises(ValidationError, match="filter"):
        PlanHints.model_validate(
            {
                "workflow": [
                    {
                        "id": "tracks",
                        "concepts": ["Track"],
                        "filter": {"invoice_lines": {"$empty": True}},
                    }
                ]
            }
        )


def test_plan_abox_query_accepts_date_bucket_group_by_hint(service) -> None:
    result = service.plan_abox_query(
        "yearly sales",
        {
            "concepts": ["Invoice"],
            "group_by": [
                {
                    "date_bucket": {
                        "property": "invoice_date",
                        "grain": "year",
                        "alias": "invoice_year",
                    }
                }
            ],
            "aggregate": [{"function": "sum", "property": "total", "alias": "revenue"}],
            "order_by": [{"property": "invoice_year"}],
        },
    )

    dsl = result["candidates"][0]["dsl"]
    assert dsl["group_by"] == [
        {"date_bucket": {"property": "invoice_date", "grain": "year", "alias": "invoice_year"}}
    ]
    assert service.query(dsl)["items"]


def test_plan_abox_query_accepts_explicit_compare_hint(service) -> None:
    result = service.plan_abox_query(
        "customer spend change between two invoice dates",
        {
            "concepts": ["Invoice"],
            "compare": {
                "entity": "customer.customer_id",
                "time": "invoice_date",
                "metric": "total",
                "mode": "between",
                "from": "2021-01-01",
                "to": "2021-02-01",
                "start_alias": "spend_start",
                "end_alias": "spend_end",
                "delta_alias": "spend_delta",
            },
            "where_compare": {"spend_delta": {"$lt": 0}},
            "order_by": [{"property": "spend_delta", "direction": "asc"}],
            "limit": 5,
        },
    )

    dsl = result["candidates"][0]["dsl"]
    assert dsl["select"] == "Invoice"
    assert dsl["compare"]["mode"] == "between"
    assert dsl["compare"]["from"] == "2021-01-01"
    assert dsl["where_compare"] == {"spend_delta": {"$lt": 0}}
    assert dsl["order_by"] == [{"property": "spend_delta", "direction": "asc"}]
    assert "aggregate" not in dsl
    service.query(dsl)


def test_plan_abox_query_recalls_concepts_from_intent(service) -> None:
    result = service.plan_abox_query("customer invoice spend")
    assert result["cannot_plan"]["code"] == "insufficient_hints"


def test_plan_abox_query_returns_candidates_for_short_unresolved_property(service) -> None:
    result = service.plan_abox_query(
        "sales by country",
        {
            "concepts": ["InvoiceLine"],
            "group_by": ["country"],
            "aggregate": [{"function": "sum", "property": "quantity", "alias": "units"}],
        },
    )

    problem = result["cannot_plan"]
    assert problem["code"] == "ambiguous_path"
    assert problem["field"] == "country"
    assert problem["concept"] == "InvoiceLine"
    paths = [candidate["path"] for candidate in problem["candidates"]]
    assert "invoice.customer.country" in paths
    assert "invoice.billing_country" in paths
    assert all(candidate["path"] != "country" for candidate in problem["candidates"])


def test_plan_abox_query_unknown_concept(service) -> None:
    result = service.plan_abox_query("x", {"concepts": ["Nope"]})
    assert "cannot_plan" in result
    assert "Nope" in result["cannot_plan"]["reason"]


def test_plan_abox_query_invalid_property(service) -> None:
    result = service.plan_abox_query("x", {"concepts": ["Invoice"], "group_by": ["no_such_field"]})
    assert "cannot_plan" in result


def test_plan_abox_query_all_candidates_are_valid_dsl(service) -> None:
    result = service.plan_abox_query(
        "customer genre spend",
        {"concepts": ["InvoiceLine"], "group_by": ["track.genre.name"]},
    )
    from oda.abox.query.dsl import Query

    for c in result["candidates"]:
        Query.model_validate(c["dsl"])  # must not raise


def test_service_delegates_plan_abox_query_to_query_planner(service, monkeypatch) -> None:
    class Planner:
        def plan(self, intent, hints=None):
            return {"candidates": [{"intent": intent, "hints": hints}]}

    monkeypatch.setattr(service, "_planner", Planner(), raising=False)

    assert service.plan_abox_query("count customers", {"concepts": ["Customer"]}) == {
        "candidates": [{"intent": "count customers", "hints": {"concepts": ["Customer"]}}]
    }


def test_plan_abox_query_compiles_dependent_multi_hop_aggregate_workflow(service) -> None:
    result = service.plan_abox_query(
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
    assert workflow[0]["dsl"].get("traverse", []) == []
    assert workflow[1]["depends_on"] == ["winner"]
    assert workflow[1]["bindings"][0]["to_filter"] == "track.album.title"
    assert service.query(workflow[0]["dsl"])["items"]


def test_plan_abox_query_workflow_accepts_in_binding_from_compare_output(service) -> None:
    result = service.plan_abox_query(
        "customers with spend decrease, then inspect their invoices",
        {
            "workflow": [
                {
                    "id": "decreased",
                    "concepts": ["Invoice"],
                    "compare": {
                        "entity": "customer.customer_id",
                        "time": "invoice_date",
                        "metric": "total",
                        "mode": "between",
                        "from": "2021-01-01",
                        "to": "2021-02-01",
                        "delta_alias": "spend_delta",
                    },
                    "where_compare": {"spend_delta": {"$lt": 0}},
                    "limit": 20,
                },
                {
                    "id": "invoices",
                    "concepts": ["Invoice"],
                    "depends_on": ["decreased"],
                    "bindings": [
                        {
                            "from_step": "decreased",
                            "from_path": "customer.customer_id",
                            "to_filter": "customer.customer_id",
                            "mode": "in",
                        }
                    ],
                    "group_by": ["billing_country"],
                    "aggregate": [{"function": "sum", "property": "total", "alias": "revenue"}],
                },
            ]
        },
    )

    workflow = result["workflow"]["steps"]
    assert workflow[1]["bindings"][0]["mode"] == "in"


def test_plan_abox_query_workflow_accepts_not_in_binding(service) -> None:
    result = service.plan_abox_query(
        "customers outside the selected group",
        {
            "workflow": [
                {
                    "id": "selected",
                    "concepts": ["Customer"],
                    "group_by": ["customer_id"],
                },
                {
                    "id": "other_invoices",
                    "concepts": ["Invoice"],
                    "depends_on": ["selected"],
                    "bindings": [
                        {
                            "from_step": "selected",
                            "from_path": "customer_id",
                            "to_filter": "customer.customer_id",
                            "mode": "not_in",
                        }
                    ],
                    "aggregate": [{"function": "count", "alias": "invoice_count"}],
                },
            ]
        },
    )

    assert result["workflow"]["steps"][1]["bindings"][0]["mode"] == "not_in"


def test_plan_abox_query_rejects_unknown_workflow_dependency(service) -> None:
    result = service.plan_abox_query(
        "x",
        {"workflow": [{"id": "second", "concepts": ["Invoice"], "depends_on": ["missing"]}]},
    )
    assert "cannot_plan" in result
    assert "missing" in result["cannot_plan"]["reason"]


def test_plan_abox_query_rejects_non_object_workflow_binding(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "plan_abox_query",
        {
            "intent": "dependent analysis",
            "hints": {
                "workflow": [
                    {
                        "id": "winner",
                        "concepts": ["InvoiceLine"],
                        "group_by": ["track.album.title"],
                        "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
                    },
                    {
                        "id": "buyers",
                        "concepts": ["InvoiceLine"],
                        "depends_on": ["winner"],
                        "bindings": ["winner.track.album.title -> track.album.title"],
                        "group_by": ["invoice.customer.country"],
                        "aggregate": [{"function": "sum", "property": "quantity", "alias": "sold"}],
                    },
                ]
            },
        },
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert "bindings" in result["error"]["message"]
    assert "from_step" in result["error"]["hint"]
