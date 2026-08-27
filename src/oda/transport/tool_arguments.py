"""Canonical validation and normalization for tool-call arguments.

REST validates these models through FastAPI. The demo agent and MCP transport
call this module explicitly so all three paths produce the same normalized
arguments before entering the application service.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..errors import OdaError
from .rest.contracts import contract_by_name


def normalize_tool_arguments(tool: str, arguments: Mapping[str, Any]) -> dict[str, Any]:
    """Validate raw arguments with the tool's canonical Pydantic request model."""
    # Python transport adapters pass optional omitted fields as ``None``;
    # removing them lets the canonical model apply its declared defaults,
    # matching an absent field in REST JSON.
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
    """Lift tolerated ``query_abox`` wrapper forms before contract validation."""
    raw = dict(arguments)
    query = raw.get("query")
    if isinstance(query, str):
        try:
            query = json.loads(query)
        except json.JSONDecodeError as exc:
            raise OdaError(
                "validation_error",
                f"query must be a JSON object, got invalid JSON string: {exc.msg}"
            ) from exc
    if isinstance(query, dict) and "query" in query:
        wrapper = dict(query)
        query = wrapper.pop("query")
        if isinstance(query, str):
            try:
                query = json.loads(query)
            except json.JSONDecodeError as exc:
                raise OdaError(
                    "validation_error",
                    "query.query must be a JSON object, got invalid JSON string: "
                    f"{exc.msg}"
                ) from exc
        if "include_refs" in wrapper and "include_refs" not in raw:
            raw["include_refs"] = wrapper["include_refs"]
    if isinstance(query, dict) and "include_refs" in query:
        query = dict(query)
        misplaced = query.pop("include_refs")
        if "include_refs" not in raw:
            raw["include_refs"] = misplaced
    raw["query"] = query
    return raw
