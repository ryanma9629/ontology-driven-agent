"""Tests for T-Box v3 Rule schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from oda.errors import OdaError
from oda.rules.registry import RuleRegistry, walk_rule_template
from oda.tbox.loader import TBoxError, load_tbox, parse_tbox


def _v3_rule(**overrides: object) -> dict[str, object]:
    rule: dict[str, object] = {
        "display_name": "Eligible customer",
        "description": "Identifies eligible customers.",
        "subject": "Customer",
        "statement": "A customer matches when eligibility evidence is present.",
        "outcome": {"name": "eligible_customer", "description": "Customer is eligible."},
    }
    rule.update(overrides)
    return {
        "version": 3,
        "object_types": {
            "Customer": {
                "description": "A customer.",
                "source": "customers",
                "properties": {"customer_id": {"type": "uuid", "description": "Identity."}},
                "key": {"parts": ["customer_id"]},
                "title": "customer_id",
            }
        },
        "rules": {"EligibleCustomer": rule},
    }


def test_v3_loads_semantic_only_rule() -> None:
    tbox = parse_tbox(_v3_rule())

    assert tbox.rules["EligibleCustomer"].implementation is None


def test_v2_cannot_declare_rules() -> None:
    raw = _v3_rule()
    raw["version"] = 2

    with pytest.raises(TBoxError, match="version 3"):
        parse_tbox(raw)


def test_v3_keeps_v2_object_identity_requirements() -> None:
    raw = _v3_rule()
    raw["object_types"] = {"Customer": {"description": "A customer.", "source": "customers"}}

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)

    assert any("version 2 requires key.parts" in error for error in exc.value.errors)

    missing_title = _v3_rule()
    del missing_title["object_types"]["Customer"]["title"]

    with pytest.raises(TBoxError) as exc:
        parse_tbox(missing_title)

    assert any("version 2 requires a title property" in error for error in exc.value.errors)


@pytest.mark.parametrize(
    "implementation",
    [
        {"result": {"subject_key": {"customer_id": "customer_id"}, "scope_bindings": {}}},
        {
            "query": {"select": "Customer"},
            "workflow": {"steps": [{"id": "matches", "rule": "OtherRule"}], "result_step": "matches"},
            "result": {"subject_key": {"customer_id": "customer_id"}, "scope_bindings": {}},
        },
    ],
)
def test_rule_implementation_requires_exactly_one_query_or_workflow(
    implementation: dict[str, object],
) -> None:
    with pytest.raises(TBoxError) as exc:
        parse_tbox(_v3_rule(implementation=implementation))

    assert any("exactly one of: query, workflow" in error for error in exc.value.errors)


def test_rule_name_must_be_pascal_case() -> None:
    raw = _v3_rule()
    raw["rules"] = {"eligible_customer": raw["rules"]["EligibleCustomer"]}

    with pytest.raises(TBoxError, match="PascalCase"):
        parse_tbox(raw)


@pytest.mark.parametrize("field", ["inputs", "constants"])
def test_rule_input_and_constant_names_must_be_snake_case(field: str) -> None:
    value: dict[str, object]
    if field == "inputs":
        value = {"asOfDate": {"type": "date", "description": "As-of date."}}
    else:
        value = {"minimumAmount": {"type": "decimal", "value": "1.00", "description": "Threshold."}}

    with pytest.raises(TBoxError, match="snake_case"):
        parse_tbox(_v3_rule(**{field: value}))


def test_rule_outcome_name_must_be_snake_case() -> None:
    with pytest.raises(TBoxError, match="snake_case"):
        parse_tbox(_v3_rule(outcome={"name": "eligibleCustomer", "description": "Customer is eligible."}))


def test_rule_enum_value_declarations_are_validated() -> None:
    with pytest.raises(TBoxError, match="enum"):
        parse_tbox(_v3_rule(inputs={"segment": {"type": "enum", "description": "Segment."}}))


def test_semantic_only_rule_rejects_enum_constant_outside_allowed_values() -> None:
    with pytest.raises(TBoxError, match="allowed values"):
        parse_tbox(
            _v3_rule(
                constants={
                    "segment": {
                        "type": "enum",
                        "value": "enterprise",
                        "values": ["retail", "business"],
                        "description": "Customer segment.",
                    }
                }
            )
        )


def test_rule_workflow_rejects_duplicate_step_ids() -> None:
    implementation = {
        "workflow": {
            "steps": [
                {"id": "matches", "rule": "OtherRule"},
                {"id": "matches", "combine": {"operator": "all_of", "inputs": ["matches", "matches"]}},
            ],
            "result_step": "matches",
        },
        "result": {"subject_key": {"customer_id": "customer_id"}, "scope_bindings": []},
    }

    with pytest.raises(TBoxError, match="duplicate workflow step id"):
        parse_tbox(_v3_rule(implementation=implementation))


def test_rule_constants_are_typed_and_json_safe() -> None:
    tbox = parse_tbox(
        _v3_rule(
            constants={
                "amount": {"type": "decimal", "value": "12.50", "description": "Amount."},
                "as_of": {"type": "date", "value": "2026-08-25", "description": "Date."},
                "at": {"type": "datetime", "value": "2026-08-25T12:30:00Z", "description": "Time."},
                "enabled": {"type": "boolean", "value": True, "description": "Flag."},
                "customer_id": {"type": "uuid", "value": "123e4567-e89b-12d3-a456-426614174000", "description": "ID."},
            }
        )
    )

    constants = tbox.rules["EligibleCustomer"].constants
    assert constants["amount"].value == "12.50"
    assert constants["as_of"].value == "2026-08-25"
    assert constants["at"].value == "2026-08-25T12:30:00Z"
    assert constants["enabled"].value is True
    assert constants["customer_id"].value == "123e4567-e89b-12d3-a456-426614174000"
    assert all(not isinstance(value.value, (Decimal, date, datetime, UUID)) for value in constants.values())


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda raw: raw["rules"]["EligibleCustomer"].update(subject="Missing"), "unknown subject"),
        (lambda raw: raw["rules"]["EligibleCustomer"].update(domains=["missing"]), "unknown domain"),
        (lambda raw: raw["rules"]["EligibleCustomer"].update(uses={"object_types": ["Missing"]}), "unknown object type"),
        (lambda raw: raw["rules"]["EligibleCustomer"].update(uses={"rules": ["Missing"]}), "unknown rule"),
    ],
)
def test_rule_references_must_exist(change, expected: str) -> None:
    raw = _v3_rule()
    raw["domains"] = {"customer": "Customer information."}
    change(raw)

    with pytest.raises(TBoxError, match=expected):
        parse_tbox(raw)


def test_rule_codes_must_be_unique() -> None:
    raw = _v3_rule(code="R001")
    raw["rules"]["OtherRule"] = _v3_rule(code="R001")["rules"]["EligibleCustomer"]

    with pytest.raises(TBoxError, match="duplicate rule code"):
        parse_tbox(raw)


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ({"EligibleCustomer": {"uses": {"rules": ["EligibleCustomer"]}}}, "EligibleCustomer -> EligibleCustomer"),
        (
            {
                "EligibleCustomer": {"uses": {"rules": ["OtherRule"]}},
                "OtherRule": {"uses": {"rules": ["ThirdRule"]}},
                "ThirdRule": {"uses": {"rules": ["EligibleCustomer"]}},
            },
            "EligibleCustomer -> OtherRule -> ThirdRule -> EligibleCustomer",
        ),
    ],
)
def test_rule_dependency_cycles_are_rejected(rules: dict[str, dict[str, object]], expected: str) -> None:
    raw = _v3_rule()
    for name, overrides in rules.items():
        rule = raw["rules"]["EligibleCustomer"].copy()
        rule.update(overrides)
        raw["rules"][name] = rule

    with pytest.raises(TBoxError, match=expected):
        parse_tbox(raw)


def _workflow_rule(steps: list[dict[str, object]], **workflow: object) -> dict[str, object]:
    return _v3_rule(
        uses={"object_types": ["Customer"], "rules": ["OtherRule"]},
        implementation={
            "workflow": {"steps": steps, "result_step": "matches", **workflow},
            "result": {"subject_key": {"customer_id": "customer_id"}, "scope_bindings": []},
        },
    )


@pytest.mark.parametrize(
    ("steps", "workflow", "expected"),
    [
        ([{"id": "matches", "rule": "UndeclaredRule"}], {}, "workflow rule step"),
        ([{"id": "matches", "query": {"select": "Missing"}}], {}, "workflow query select"),
        ([{"id": "other", "query": {"select": "Customer"}}], {}, "result_step"),
        ([{"id": "matches", "query": {"select": "Customer"}}], {"assessed_step": "missing"}, "assessed_step"),
        ([{"id": "matches", "combine": {"operator": "all_of", "inputs": ["a", "b"]}}], {}, "combine input"),
        (
            [
                {"id": "matches", "combine": {"operator": "all_of", "inputs": ["second", "seed"]}},
                {"id": "second", "combine": {"operator": "all_of", "inputs": ["matches", "seed"]}},
                {"id": "seed", "query": {"select": "Customer"}},
            ],
            {},
            "matches -> second -> matches",
        ),
    ],
)
def test_workflow_references_and_graph_are_validated(
    steps: list[dict[str, object]], workflow: dict[str, object], expected: str
) -> None:
    raw = _workflow_rule(steps, **workflow)
    raw["rules"]["OtherRule"] = _v3_rule()["rules"]["EligibleCustomer"]

    with pytest.raises(TBoxError, match=expected):
        parse_tbox(raw)


def test_workflow_rule_step_rejects_unknown_input() -> None:
    raw = _workflow_rule([{"id": "matches", "rule": "OtherRule", "inputs": {"typo": "value"}}])
    raw["rules"]["OtherRule"] = _v3_rule(
        inputs={"as_of": {"type": "date", "description": "Assessment date."}}
    )["rules"]["EligibleCustomer"]

    with pytest.raises(TBoxError, match="unknown workflow rule input 'typo'"):
        parse_tbox(raw)


def test_rule_registry_resolves_names_codes_and_dependency_order_deterministically() -> None:
    raw = _v3_rule(code="R001", uses={"rules": ["Alpha", "Beta"]})
    raw["rules"]["Alpha"] = _v3_rule(code="R002", uses={"rules": ["Gamma"]})["rules"]["EligibleCustomer"]
    raw["rules"]["Beta"] = _v3_rule(code="R003", uses={"rules": ["Gamma"]})["rules"]["EligibleCustomer"]
    raw["rules"]["Gamma"] = _v3_rule(code="R004")["rules"]["EligibleCustomer"]
    registry = RuleRegistry(parse_tbox(raw))

    assert registry.resolve("EligibleCustomer").name == "EligibleCustomer"
    assert registry.resolve("R002").name == "Alpha"
    assert registry.dependency_order("EligibleCustomer", max_depth=3) == ["Gamma", "Alpha", "Beta", "EligibleCustomer"]
    assert registry.dependency_order("R001", max_depth=3) == ["Gamma", "Alpha", "Beta", "EligibleCustomer"]
    assert registry.used_by("Gamma") == ["Alpha", "Beta"]
    with pytest.raises(OdaError, match="unknown rule") as exc:
        registry.resolve("Missing")
    assert exc.value.code == "unknown_rule"


def test_walk_rule_template_visits_every_nested_value_with_structural_paths() -> None:
    template = {"where": {"amount": {"$lte": {"$constant": "limit"}}}, "project": ["customer_id"]}

    assert list(walk_rule_template(template)) == [
        (("where", "amount", "$lte", "$constant"), "limit"),
        (("project", "0"), "customer_id"),
    ]


def test_tracked_chinook_tbox_loads_the_v3_high_value_invoice_rule_strictly() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)

    rule = tbox.rules["HighValueInvoice"]
    assert rule.subject == "Invoice"
    assert rule.implementation is not None
    assert rule.implementation.query is not None
