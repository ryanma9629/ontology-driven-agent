"""Tests for T-Box v3 Rule schemas."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from oda.tbox.loader import TBoxError, parse_tbox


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
