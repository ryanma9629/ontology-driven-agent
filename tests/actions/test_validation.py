"""T-Box-derived Action intent and result validation tests."""

from __future__ import annotations

from decimal import Decimal

import pytest

from oda.abox.actions.contracts import ActionActor, InvokeActionRequest
from oda.abox.actions.validation import (
    resolve_action,
    validate_intent,
    validate_outputs,
)
from oda.errors import OdaError
from oda.tbox.loader import parse_tbox


def _tbox():
    return parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "A sellable audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {
                        "track_id": {"type": "int", "description": "Stable identity."},
                    },
                    "actions": {
                        "set_unit_price": {
                            "description": "Set the price for this track.",
                            "aliases": ["set price"],
                            "idempotent": True,
                            "inputs": {
                                "unit_price": {
                                    "type": "decimal",
                                    "required": True,
                                    "description": "The new price.",
                                    "minimum": "0.00",
                                },
                                "label": {
                                    "type": "string",
                                    "description": "An optional audit label.",
                                    "min_length": 3,
                                    "max_length": 16,
                                },
                            },
                            "outputs": {
                                "unit_price": {
                                    "type": "decimal",
                                    "required": True,
                                    "description": "The applied price.",
                                },
                            },
                            "effect": "sql",
                            "sql": {
                                "write": True,
                                "statement": "UPDATE tracks SET unit_price = :unit_price WHERE track_id = :id",
                            },
                        }
                    },
                }
            },
        }
    )


def _request(**overrides):
    payload = {
        "mode": "execute",
        "concept": "Track",
        "action": "set_unit_price",
        "key": 7,
        "args": {"unit_price": "1.290", "label": "spring"},
        "idempotency_key": "set-track-7-price-1",
    }
    payload.update(overrides)
    return InvokeActionRequest.model_validate(payload)


def test_validate_intent_normalizes_target_and_decimal_without_target_override() -> None:
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")
    intent = validate_intent(ActionActor("tenant-a", "agent-a"), _request(), resolved)

    assert intent.target_key == {"track_id": 7}
    assert intent.args == {"unit_price": "1.290", "label": "spring"}
    assert intent.bound_parameters == {
        "id": 7,
        "key_track_id": 7,
        "unit_price": "1.290",
        "label": "spring",
    }


def test_validate_intent_rejects_unknown_or_reserved_input_names() -> None:
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")
    request = _request(args={"unit_price": "1.29", "id": 99})

    with pytest.raises(OdaError, match="unknown input"):
        validate_intent(ActionActor("tenant-a", "agent-a"), request, resolved)


def test_validate_intent_rejects_boolean_as_an_integer_key() -> None:
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")

    with pytest.raises(OdaError, match="must be an int"):
        validate_intent(ActionActor("tenant-a", "agent-a"), _request(key=True), resolved)


def test_validate_intent_enforces_declared_scalar_bounds() -> None:
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")

    with pytest.raises(OdaError, match="at least 0.00"):
        validate_intent(
            ActionActor("tenant-a", "agent-a"),
            _request(args={"unit_price": "-0.01", "label": "spring"}),
            resolved,
        )

    with pytest.raises(OdaError, match="at least 3 characters"):
        validate_intent(
            ActionActor("tenant-a", "agent-a"),
            _request(args={"unit_price": "1.29", "label": "x"}),
            resolved,
        )


def test_validate_outputs_rejects_unknown_fields_and_preserves_exact_decimal_wire_value() -> None:
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")

    assert validate_outputs(resolved, {"unit_price": Decimal("1.290")}) == {
        "unit_price": "1.290"
    }
    with pytest.raises(OdaError, match="unknown output"):
        validate_outputs(resolved, {"unit_price": "1.29", "sql": "secret"})


def test_execution_version_tracks_binding_and_adapter_changes() -> None:
    tbox = _tbox()
    first = resolve_action(tbox, "schema-v1", "Track", "set_unit_price")
    same = resolve_action(tbox, "schema-v1", "Track", "set_unit_price")
    adapter = resolve_action(tbox, "schema-v1", "Track", "set_unit_price", adapter_version="builtin-v2")
    changed = tbox.model_copy(deep=True)
    changed.object_types["Track"].actions["set_unit_price"].sql.statement += " AND unit_price > 0"
    binding = resolve_action(changed, "schema-v1", "Track", "set_unit_price")
    assert first.execution_ver == same.execution_ver
    assert len({first.execution_ver, adapter.execution_ver, binding.execution_ver}) == 3


def test_derived_schemas_are_valid_json_schema_with_exact_decimal_bounds():
    from jsonschema import Draft202012Validator
    resolved = resolve_action(_tbox(), "schema-v1", "Track", "set_unit_price")
    Draft202012Validator.check_schema(resolved.input_schema)
    Draft202012Validator.check_schema(resolved.output_schema)
    assert resolved.input_schema["properties"]["unit_price"]["x-decimal-minimum"] == "0.00"
