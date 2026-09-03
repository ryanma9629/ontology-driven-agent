"""Public-contract tests for the durable Action service."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from oda.abox.actions.contracts import InvokeActionRequest


@pytest.mark.parametrize("payload,valid", [
    ({"mode": "preview", "concept": "Track", "action": "rename"}, True),
    ({"mode": "execute", "concept": "Track", "action": "rename"}, True),
    ({"mode": "status", "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce"}, True),
    ({"mode": "execute", "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce"}, True),
    ({"mode": "preview"}, False),
    ({"mode": "execute", "concept": "", "action": "rename"}, False),
    ({"mode": "status", "invocation_id": None}, False),
    ({"mode": "preview", "concept": "Track", "action": "rename", "invocation_id": None}, False),
    ({"mode": "status", "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce", "args": None}, False),
])
def test_json_schema_matches_mutually_exclusive_request_forms(payload, valid):
    from jsonschema import Draft202012Validator
    schema = InvokeActionRequest.model_json_schema()
    Draft202012Validator.check_schema(schema)
    validator = Draft202012Validator(schema)
    assert validator.is_valid(payload) is valid


def test_mode_is_required_even_for_an_existing_invocation() -> None:
    with pytest.raises(ValidationError, match="mode"):
        InvokeActionRequest.model_validate(
            {"invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce"}
        )


def test_status_rejects_business_arguments() -> None:
    with pytest.raises(ValidationError, match="status"):
        InvokeActionRequest.model_validate(
            {
                "mode": "status",
                "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce",
                "args": {"unit_price": "1.29"},
            }
        )


def test_existing_invocation_forms_reject_explicit_null_business_fields() -> None:
    with pytest.raises(ValidationError, match="status"):
        InvokeActionRequest.model_validate(
            {
                "mode": "status",
                "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce",
                "args": None,
            }
        )

    with pytest.raises(ValidationError, match="either"):
        InvokeActionRequest.model_validate(
            {
                "mode": "execute",
                "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce",
                "key": None,
            }
        )


def test_preview_requires_a_new_action_reference() -> None:
    with pytest.raises(ValidationError, match="concept"):
        InvokeActionRequest.model_validate({"mode": "preview", "action": "rename"})


def test_execute_accepts_exactly_one_of_new_or_existing_invocation_forms() -> None:
    with pytest.raises(ValidationError, match="either"):
        InvokeActionRequest.model_validate(
            {
                "mode": "execute",
                "concept": "Track",
                "action": "set_unit_price",
                "key": 1,
                "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce",
            }
        )

    request = InvokeActionRequest.model_validate(
        {
            "mode": "execute",
            "concept": "Track",
            "action": "set_unit_price",
            "key": 1,
            "args": {"unit_price": "1.29"},
            "idempotency_key": "price-track-1-v2",
        }
    )
    assert request.concept == "Track"
    assert request.invocation_id is None


def test_request_rejects_legacy_write_control_fields() -> None:
    with pytest.raises(ValidationError, match="dry_run"):
        InvokeActionRequest.model_validate(
            {
                "mode": "preview",
                "concept": "Track",
                "action": "set_unit_price",
                "key": 1,
                "dry_run": True,
            }
        )
