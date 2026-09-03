"""Canonical validation and normalization for tool-call arguments.

REST validates these models through FastAPI. The demo agent and MCP transport
call this module explicitly so all three paths produce the same normalized
arguments before entering the application service.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..errors import OdaError
from .rest.contracts import contract_by_name


def normalize_tool_arguments(tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Validate raw arguments with the tool's canonical Pydantic request model."""
    # Python transport adapters pass optional omitted fields as ``None``;
    # removing them lets the canonical model apply its declared defaults,
    # matching an absent field in REST JSON.
    if tool == "invoke_action":
        # Presence is part of the Action contract: even null legacy/spoofed
        # fields must be rejected, and status cannot include business intent.
        from ..abox.actions.contracts import InvokeActionRequest
        return InvokeActionRequest.model_validate(dict(arguments)).model_dump(exclude_unset=True)
    raw = {key: value for key, value in dict(arguments).items() if value is not None}
    if tool == "query_abox":
        raw = normalize_query_abox_arguments(raw)
    try:
        contract = contract_by_name(tool)
    except KeyError:
        # Preserve the caller's canonical unknown-tool handling.
        return raw
    if contract.input_model is None:
        return raw
    return contract.input_model.model_validate(raw).model_dump(
        by_alias=True, exclude_none=True
    )


def normalize_query_abox_arguments(arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Reject the retired structured-query wrapper instead of translating it."""
    raw = dict(arguments)
    if "query" in raw:
        raise OdaError(
            "validation_error",
            "query_abox no longer accepts a structured query object.",
            "Pass Modeled SQL as sql plus a separate parameters object; use get_ontology_entity to inspect Models and Links first.",
        )
    return raw
