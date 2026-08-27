"""Tests for transport-neutral tool argument normalization."""

from __future__ import annotations

import pytest


@pytest.mark.parametrize("tool", [
    "find_ontology_entities",
    "get_ontology_entity",
    "query_abox",
    "invoke_action",
    "find_entity_paths",
    "inspect_abox",
    "plan_abox_query",
    "find_properties",
    "list_ontology_entities",
    "evaluate_rule",
])
def test_static_tool_request_models_forbid_unknown_top_level_fields(tool: str) -> None:
    from oda.transport.rest.contracts import contract_by_name

    model = contract_by_name(tool).input_model
    assert model is not None
    assert model.model_config.get("extra") == "forbid"


def test_normalize_tool_arguments_uses_canonical_query_contract() -> None:
    from oda.transport.tool_arguments import normalize_tool_arguments

    normalized = normalize_tool_arguments(
        "query_abox",
        {
            "query": {
                "select": "Track",
                "include_refs": True,
            }
        },
    )

    assert normalized == {
        "query": {
            "select": "Track",
            "where": {},
            "traverse": [],
            "group_by": [],
            "aggregate": [],
            "having": {},
            "where_compare": {},
            "order_by": [],
            "limit": 100,
            "offset": 0,
        },
        "digest": True,
        "include_refs": True,
    }


def test_normalize_tool_arguments_rejects_unknown_top_level_fields() -> None:
    from pydantic import ValidationError

    from oda.transport.tool_arguments import normalize_tool_arguments

    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        normalize_tool_arguments(
            "find_ontology_entities",
            {"query": "invoice", "invented_option": True},
        )
