"""Backend-neutral RulePlan compilation tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import UUID

import pytest

from oda.errors import OdaError
from oda.rules.compiler import RuleCompiler
from oda.rules.plan import DependencyRuleNode, QueryNode, SetNode
from oda.tbox.loader import TBoxError, parse_tbox
from oda.tbox.model import TBox


def _object_types() -> dict[str, object]:
    return {
        "Customer": {
            "description": "A customer.",
            "source": "customers",
            "key": {"parts": ["customer_id"]},
            "title": "name",
            "properties": {
                "customer_id": {"type": "uuid", "description": "Identity."},
                "name": {"type": "string", "description": "Name."},
                "region": {"type": "string", "description": "Region."},
            },
        },
        "Event": {
            "description": "An observed customer event.",
            "source": "events",
            "key": {"parts": ["event_id"]},
            "title": "event_id",
            "properties": {
                "event_id": {"type": "uuid", "description": "Identity."},
                "customer_id": {"type": "uuid", "description": "Customer identity."},
                "observed_on": {"type": "date", "description": "Observation date."},
                "amount": {"type": "decimal", "description": "Amount."},
            },
            "links": {
                "customer": {
                    "target": "Customer",
                    "cardinality": "N:1",
                    "source": {
                        "pairs": [
                            {
                                "source_property": "customer_id",
                                "target_property": "customer_id",
                            }
                        ]
                    },
                    "description": "Owning customer.",
                }
            },
        },
        "Account": {
            "description": "An account.",
            "source": "accounts",
            "key": {"parts": ["account_id"]},
            "title": "account_id",
            "properties": {
                "account_id": {"type": "uuid", "description": "Identity."}
            },
        },
    }


def _semantic_rule(subject: str = "Customer", **overrides: object) -> dict[str, object]:
    rule: dict[str, object] = {
        "display_name": "Base rule",
        "description": "A dependency rule.",
        "subject": subject,
        "statement": "The dependency matches.",
        "outcome": {"name": "base_match", "description": "The dependency matched."},
    }
    rule.update(overrides)
    return rule


def _single_rule(**overrides: object) -> dict[str, object]:
    rule = _semantic_rule(
        display_name="Recent event",
        description="Finds customers with a recent event.",
        statement="A customer matches when a qualifying event exists.",
        uses={"object_types": ["Event"]},
        inputs={"as_of": {"type": "date", "description": "Assessment date."}},
        constants={
            "minimum_amount": {
                "type": "decimal",
                "value": "12.50",
                "description": "Minimum amount.",
            }
        },
        outcome={"name": "recent_event", "description": "A recent event exists."},
        implementation={
            "query": {
                "select": "Event",
                "where": {
                    "observed_on": {"$lte": {"$input": "as_of"}},
                    "amount": {"$gte": {"$constant": "minimum_amount"}},
                },
                "project": ["customer_id"],
            },
            "result": {
                "subject_key": {"customer_id": "customer_id"},
                "scope_bindings": {"customer_id": "customer_id"},
            },
        },
    )
    rule.update(overrides)
    return rule


def _raw_tbox(rule: dict[str, object], **rules: dict[str, object]) -> dict[str, object]:
    return {
        "version": 3,
        "object_types": _object_types(),
        "rules": {"RecentEvent": rule, **rules},
    }


def _unchecked_tbox(rule: dict[str, object], **rules: dict[str, object]) -> TBox:
    return TBox.model_validate(_raw_tbox(rule, **rules))


def test_single_query_normalizes_to_result_query_node() -> None:
    compiler = RuleCompiler(_unchecked_tbox(_single_rule()))

    plan = compiler.compile("RecentEvent", {"as_of": "2026-08-25"})

    assert plan.rule == "RecentEvent"
    assert plan.subject == "Customer"
    assert plan.subject_key_parts == ("customer_id",)
    assert plan.result_step == "result"
    assert plan.assessed_step is None
    assert plan.bound_inputs == {"as_of": date(2026, 8, 25)}
    assert len(plan.nodes) == 1
    assert plan.nodes[0] == QueryNode(
        id="result",
        query=plan.nodes[0].query,
        scope_bindings=(("customer_id", "customer_id"),),
    )
    assert plan.nodes[0].query.where == {
        "observed_on": {"$lte": date(2026, 8, 25)},
        "amount": {"$gte": Decimal("12.50")},
    }


def _workflow_rule(operator: str = "all_of") -> dict[str, object]:
    return _semantic_rule(
        display_name="Composed rule",
        description="Combines a query and dependency.",
        statement="Both sources determine the outcome.",
        uses={"object_types": ["Event"], "rules": ["BaseRule"]},
        inputs={"as_of": {"type": "date", "description": "Assessment date."}},
        outcome={"name": "composed_match", "description": "The composition matched."},
        implementation={
            "workflow": {
                "steps": [
                    {
                        "id": "result",
                        "combine": {"operator": operator, "inputs": ["events", "base"]},
                    },
                    {
                        "id": "events",
                        "query": {
                            "select": "Event",
                            "where": {"observed_on": {"$lte": {"$input": "as_of"}}},
                            "project": ["customer_id"],
                        },
                    },
                    {"id": "base", "rule": "BaseRule"},
                ],
                "result_step": "result",
                "assessed_step": "events",
            },
            "result": {
                "subject_key": {"customer_id": "customer_id"},
                "scope_bindings": [
                    {
                        "step": "events",
                        "subject_key": "customer_id",
                        "to_filter": "customer_id",
                    }
                ],
            },
        },
    )


def test_workflow_is_topologically_sorted_with_declaration_order_tie_breaking() -> None:
    compiler = RuleCompiler(
        _unchecked_tbox(_workflow_rule(), BaseRule=_semantic_rule())
    )

    plan = compiler.compile("RecentEvent", {"as_of": "2026-08-25"})

    assert [node.id for node in plan.nodes] == ["events", "base", "result"]
    assert plan.assessed_step == "events"
    assert plan.nodes[0].scope_bindings == (("customer_id", "customer_id"),)
    assert plan.nodes[1] == DependencyRuleNode(id="base", rule="BaseRule", inputs={})


@pytest.mark.parametrize("operator", ["all_of", "any_of", "exclude"])
def test_workflow_compiles_all_set_operators(operator: str) -> None:
    plan = RuleCompiler(
        _unchecked_tbox(_workflow_rule(operator), BaseRule=_semantic_rule())
    ).compile("RecentEvent", {"as_of": "2026-08-25"})

    assert plan.nodes[-1] == SetNode(
        id="result", operator=operator, inputs=("events", "base")
    )


def test_query_schema_validation_happens_after_template_binding() -> None:
    rule = _single_rule(
        inputs={
            "as_of": {"type": "date", "description": "Assessment date."},
            "limit": {"type": "int", "description": "Query limit."},
        },
    )
    rule["implementation"]["query"]["limit"] = {"$input": "limit"}
    compiler = RuleCompiler(_unchecked_tbox(rule))

    plan = compiler.compile("RecentEvent", {"as_of": "2026-08-25", "limit": "7"})

    assert plan.nodes[0].query.limit == 7


@pytest.mark.parametrize(
    "path",
    ["missing", "missing.name", "customer.missing"],
)
def test_compile_rejects_unknown_property_and_link_paths(path: str) -> None:
    rule = _single_rule()
    rule["implementation"]["query"]["where"] = {path: "value"}

    with pytest.raises(OdaError, match="not found") as exc:
        RuleCompiler(_unchecked_tbox(rule)).compile("RecentEvent", {"as_of": "2026-08-25"})

    assert exc.value.code == "unknown_concept"


def test_compile_rejects_query_concepts_not_declared_in_uses() -> None:
    rule = _single_rule(uses={"object_types": []})

    with pytest.raises(OdaError, match="uses.object_types") as exc:
        RuleCompiler(_unchecked_tbox(rule)).compile("RecentEvent", {"as_of": "2026-08-25"})

    assert exc.value.code == "validation_error"


def test_compile_rejects_dependency_with_incompatible_subject() -> None:
    compiler = RuleCompiler(
        _unchecked_tbox(_workflow_rule(), BaseRule=_semantic_rule(subject="Account"))
    )

    with pytest.raises(OdaError, match="incompatible subject") as exc:
        compiler.compile("RecentEvent", {"as_of": "2026-08-25"})

    assert exc.value.code == "validation_error"


@pytest.mark.parametrize(
    "subject_key",
    [{}, {"customer_id": "customer_id", "extra": "event_id"}],
)
def test_compile_requires_exact_subject_key_coverage(subject_key: dict[str, str]) -> None:
    rule = _single_rule()
    rule["implementation"]["result"]["subject_key"] = subject_key

    with pytest.raises(OdaError, match="exactly cover") as exc:
        RuleCompiler(_unchecked_tbox(rule)).compile("RecentEvent", {"as_of": "2026-08-25"})

    assert exc.value.code == "validation_error"


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        (
            {"step": "missing", "subject_key": "customer_id", "to_filter": "customer_id"},
            "unknown scope step",
        ),
        (
            {"step": "events", "subject_key": "missing", "to_filter": "customer_id"},
            "subject key",
        ),
        (
            {"step": "events", "subject_key": "customer_id", "to_filter": "missing"},
            "not found",
        ),
        (
            {"step": "base", "subject_key": "customer_id", "to_filter": "customer_id"},
            "query step",
        ),
    ],
)
def test_compile_validates_workflow_scope_bindings(
    binding: dict[str, str], expected: str
) -> None:
    rule = _workflow_rule()
    rule["implementation"]["result"]["scope_bindings"] = [binding]
    compiler = RuleCompiler(_unchecked_tbox(rule, BaseRule=_semantic_rule()))

    with pytest.raises(OdaError, match=expected) as exc:
        compiler.compile("RecentEvent", {"as_of": "2026-08-25"})

    assert exc.value.code == "validation_error"


def test_validate_definition_supplies_deterministic_typed_sample_values() -> None:
    zero_uuid = "00000000-0000-0000-0000-000000000000"
    rule = _semantic_rule(
        uses={"object_types": ["Event"]},
        inputs={
            "as_of": {"type": "date", "description": "Date."},
            "amount": {"type": "decimal", "description": "Amount."},
            "enabled": {"type": "boolean", "description": "Flag."},
            "event_id": {"type": "uuid", "description": "Identifier."},
            "segment": {
                "type": "enum",
                "values": ["retail", "business"],
                "description": "Segment.",
            },
        },
        implementation={
            "query": {
                "select": "Event",
                "where": {
                    "observed_on": {"$lte": {"$input": "as_of"}},
                    "amount": {"$gte": {"$input": "amount"}},
                    "event_id": {"$eq": {"$input": "event_id"}},
                },
                "limit": 1,
            },
            "result": {
                "subject_key": {"customer_id": "customer_id"},
                "scope_bindings": {"customer_id": "customer_id"},
            },
        },
    )
    compiler = RuleCompiler(_unchecked_tbox(rule))

    assert compiler.validate_definition("RecentEvent") is None
    plan = compiler.compile(
        "RecentEvent",
        {
            "as_of": "1970-01-01",
            "amount": 0,
            "enabled": False,
            "event_id": zero_uuid,
            "segment": "retail",
        },
    )
    assert plan.bound_inputs == {
        "as_of": date(1970, 1, 1),
        "amount": Decimal("0"),
        "enabled": False,
        "event_id": UUID(int=0),
        "segment": "retail",
    }


def test_parse_tbox_surfaces_static_implementation_errors() -> None:
    rule = _single_rule()
    rule["implementation"]["query"]["project"] = ["missing"]

    with pytest.raises(TBoxError) as exc:
        parse_tbox(_raw_tbox(rule))

    assert any("rules.RecentEvent.implementation" in error for error in exc.value.errors)
    assert any("not found" in error for error in exc.value.errors)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        (
            {
                "select": "Event",
                "group_by": ["customer_id"],
                "aggregate": [{"function": "sum", "property": "amount", "alias": "total"}],
                "order_by": [{"property": "missing"}],
            },
            "order_by",
        ),
        (
            {
                "select": "Event",
                "group_by": ["customer_id"],
                "aggregate": [{"function": "sum", "property": "amount", "alias": "total"}],
                "having": {"total": {"$gt": "bad"}},
            },
            "expects a number",
        ),
        (
            {
                "select": "Event",
                "compare": {
                    "entity": "customer_id",
                    "time": "observed_on",
                    "metric": "amount",
                    "mode": "previous_period",
                    "delta_alias": "change",
                },
                "where_compare": {"change": {"$lt": "bad"}},
            },
            "expects a number",
        ),
    ],
)
def test_validate_definition_rejects_semantics_relational_compiler_would_reject(
    query: dict[str, object], expected: str
) -> None:
    rule = _single_rule(
        implementation={
            "query": query,
            "result": {
                "subject_key": {"customer_id": "customer_id"},
                "scope_bindings": {},
            },
        }
    )

    with pytest.raises(OdaError, match=expected):
        RuleCompiler(_unchecked_tbox(rule)).validate_definition("RecentEvent")


def test_compile_rejects_result_binding_omitted_by_explicit_projection() -> None:
    rule = _single_rule()
    rule["implementation"]["query"]["project"] = ["amount"]

    with pytest.raises(OdaError, match="does not output.*customer_id") as exc:
        RuleCompiler(_unchecked_tbox(rule)).compile(
            "RecentEvent", {"as_of": "2026-08-25"}
        )

    assert exc.value.code == "validation_error"


def test_set_result_requires_each_contributing_query_to_output_subject_binding() -> None:
    rule = _workflow_rule()
    rule["implementation"]["workflow"]["steps"][1]["query"]["project"] = ["amount"]

    with pytest.raises(OdaError, match="events.*does not output.*customer_id"):
        RuleCompiler(_unchecked_tbox(rule, BaseRule=_semantic_rule())).compile(
            "RecentEvent", {"as_of": "2026-08-25"}
        )


def test_assessed_step_query_must_output_subject_binding() -> None:
    rule = _workflow_rule()
    workflow = rule["implementation"]["workflow"]
    workflow["steps"] = [
        {"id": "base", "rule": "BaseRule"},
        {
            "id": "events",
            "query": {"select": "Event", "project": ["amount"]},
        },
    ]
    workflow["result_step"] = "base"
    workflow["assessed_step"] = "events"
    rule["implementation"]["result"]["scope_bindings"] = []

    with pytest.raises(OdaError, match="events.*does not output.*customer_id"):
        RuleCompiler(_unchecked_tbox(rule, BaseRule=_semantic_rule())).compile(
            "RecentEvent", {"as_of": "2026-08-25"}
        )
