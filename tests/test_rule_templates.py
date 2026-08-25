"""Typed, non-evaluating Rule template binding tests."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from oda.errors import OdaError
from oda.rules.templates import bind_rule_values, bind_template
from oda.tbox.rules import RuleDef


def _rule(**overrides: object) -> RuleDef:
    raw: dict[str, object] = {
        "display_name": "Typed rule",
        "description": "Exercises typed Rule inputs.",
        "subject": "Customer",
        "statement": "A typed rule statement.",
        "inputs": {
            "count": {"type": "int", "description": "Count."},
            "as_of": {"type": "date", "description": "Assessment date."},
            "segment": {
                "type": "enum",
                "values": ["retail", "business"],
                "description": "Customer segment.",
            },
            "optional_note": {
                "type": "string",
                "required": False,
                "description": "Optional note.",
            },
        },
        "constants": {
            "threshold": {
                "type": "decimal",
                "value": "12.50",
                "description": "Fixed threshold.",
            }
        },
        "outcome": {"name": "typed_match", "description": "The Rule matched."},
    }
    raw.update(overrides)
    return RuleDef.model_validate(raw)


def test_bind_rule_values_coerces_scalars_and_keeps_typed_values() -> None:
    bound = bind_rule_values(
        _rule(),
        {"count": "7", "as_of": "2026-08-25", "segment": "retail"},
    )

    assert bound == {"count": 7, "as_of": date(2026, 8, 25), "segment": "retail"}


def test_bind_rule_values_rejects_missing_required_input() -> None:
    with pytest.raises(OdaError, match="as_of") as exc:
        bind_rule_values(_rule(), {"count": 7, "segment": "retail"})

    assert exc.value.code == "rule_input_missing"


def test_bind_rule_values_rejects_unknown_input_including_constant_names() -> None:
    with pytest.raises(OdaError, match="threshold") as exc:
        bind_rule_values(
            _rule(),
            {
                "count": 7,
                "as_of": "2026-08-25",
                "segment": "retail",
                "threshold": 99,
            },
        )

    assert exc.value.code == "rule_input_invalid"

def test_bind_rule_values_validates_enum_literals() -> None:
    with pytest.raises(OdaError, match="segment") as exc:
        bind_rule_values(
            _rule(),
            {"count": 7, "as_of": "2026-08-25", "segment": "government"},
        )

    assert exc.value.code == "rule_input_invalid"


def test_bind_template_recurses_through_lists_and_mappings() -> None:
    bound = bind_template(
        {
            "where": {
                "observed_on": {"$lte": {"$input": "as_of"}},
                "amount": {"$gte": {"$constant": "threshold"}},
            },
            "project": ["customer_id", {"$input": "count"}],
        },
        {"as_of": date(2026, 8, 25), "count": 7},
        {"threshold": Decimal("12.50")},
    )

    assert bound == {
        "where": {
            "observed_on": {"$lte": date(2026, 8, 25)},
            "amount": {"$gte": Decimal("12.50")},
        },
        "project": ["customer_id", 7],
    }


@pytest.mark.parametrize(
    ("template", "expected"),
    [
        ({"$input": "missing"}, "input"),
        ({"$constant": "missing"}, "constant"),
    ],
)
def test_bind_template_rejects_unknown_references(template: object, expected: str) -> None:
    with pytest.raises(OdaError, match=expected) as exc:
        bind_template(template, {}, {})

    assert exc.value.code == "rule_input_invalid"


def test_bind_template_rejects_string_interpolation() -> None:
    with pytest.raises(OdaError, match="interpolation") as exc:
        bind_template("before-$input.as_of", {"as_of": date(2026, 8, 25)}, {})

    assert exc.value.code == "rule_input_invalid"


@pytest.mark.parametrize(
    "template",
    [
        {"$input": "as_of", "fallback": "today"},
        {"$constant": "threshold", "fallback": 0},
    ],
)
def test_bind_template_reference_nodes_must_have_exactly_one_key(template: object) -> None:
    with pytest.raises(OdaError, match="exactly one key") as exc:
        bind_template(
            template,
            {"as_of": date(2026, 8, 25)},
            {"threshold": Decimal("12.50")},
        )

    assert exc.value.code == "rule_input_invalid"
