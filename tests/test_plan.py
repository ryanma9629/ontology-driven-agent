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


def _tool_names(steps):
    return [s["tool"] for s in steps]


def test_plan_task_analysis_goal() -> None:
    from ontoda.plan import plan_task

    result = plan_task("compare USA and Canada customers' music preferences")
    assert result["goal_type"] == "analysis"
    names = _tool_names(result["steps"])
    # the tried-and-true analysis chain, in order
    assert "recall_ontology" in names
    assert "relate" in names
    assert "property_values" in names
    assert "plan_query" in names
    assert "query_ontology" in names
    assert "verify" in names
    assert names.index("plan_query") < names.index("query_ontology")


def test_plan_task_assertion_goal() -> None:
    from ontoda.plan import plan_task

    result = plan_task("is the total spend of USA 523.06?")
    assert result["goal_type"] == "assertion"
    names = _tool_names(result["steps"])
    assert "query_ontology" in names and "verify" in names


def test_plan_task_lookup_goal() -> None:
    from ontoda.plan import plan_task

    result = plan_task("list all customers in Brazil")
    assert result["goal_type"] == "lookup"


def test_plan_task_unknown_falls_back() -> None:
    from ontoda.plan import plan_task

    result = plan_task("qwertyuiop asdfghjkl")
    assert result["goal_type"] == "unknown"


def test_plan_task_steps_have_required_fields() -> None:
    from ontoda.plan import plan_task

    result = plan_task("compare A vs B")
    for step in result["steps"]:
        assert {"step", "tool", "args", "description", "on_failure"} <= set(step)


def test_classify_action_and_explanation() -> None:
    from ontoda.plan import _classify

    assert _classify("change track 1 unit price to 1.29") == "action"
    assert _classify("delete the playlist named 'Road Trip'") == "action"
    assert _classify("notify the external service about this playlist") == "action"
    assert _classify("把价格改成 1.29") == "action"
    assert _classify("why did sales drop last quarter") == "explanation"
    assert _classify("为什么上季度营收下滑") == "explanation"


def test_classify_fixes_misclassification() -> None:
    from ontoda.plan import _classify

    assert _classify("what are the top 3 genres") == "analysis"  # was: assertion
    assert _classify("recommend an album for a metal fan") == "analysis"


def test_plan_task_action_goal() -> None:
    from ontoda.plan import plan_task

    result = plan_task("change the unit price of track 1")
    assert result["goal_type"] == "action"
    names = _tool_names(result["steps"])
    assert "expand" in names
    assert "invoke_action" in names
    assert names.index("expand") < names.index("invoke_action")


def test_plan_task_explanation_goal() -> None:
    from ontoda.plan import plan_task

    result = plan_task("why did sales drop last quarter")
    assert result["goal_type"] == "explanation"
    names = _tool_names(result["steps"])
    assert "relate" in names
    assert names.count("query_ontology") >= 2  # baseline + breakdown
