"""Tests for the MCP transport: the same five tools via FastMCP."""

from __future__ import annotations

import asyncio

import pytest

from oda.transport.mcp import create_mcp
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def mcp(engine):
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    return create_mcp(service)


def _tool_names(mcp) -> set:
    return {t.name for t in asyncio.run(mcp.list_tools())}


def _call(mcp, name: str, **kwargs) -> dict:
    """Invoke a tool; FastMCP returns different shapes for str vs dict returns."""
    import json

    result = asyncio.run(mcp.call_tool(name, kwargs))
    if isinstance(result, tuple):
        return result[1]
    return json.loads(result[0].text)


def test_five_tools_registered(mcp) -> None:
    assert _tool_names(mcp) == {
        "recall_ontology",
        "expand",
        "query_ontology",
        "invoke_action",
        "ontology_domains",
        "relate",
        "property_values",
        "sample",
        "plan_query",
        "verify",
        "property_lookup",
        "list_concepts",
        "column_stats",
    }


def test_recall_tool(mcp) -> None:
    result = _call(mcp, "recall_ontology", query="bill")
    assert result["ok"] is True
    assert result["data"]["cards"][0]["name"] == "Invoice"


def test_expand_tool(mcp) -> None:
    result = _call(mcp, "expand", concept="Invoice")
    assert result["ok"] is True
    assert "customer" in result["data"]["concept"]["links"]


def test_query_tool(mcp) -> None:
    result = _call(mcp, "query_ontology", query={"select": "Employee"})
    assert result["ok"] is True
    assert len(result["data"]["items"]) == 8


def test_query_error_envelope(mcp) -> None:
    result = _call(mcp, "query_ontology", query={"select": "Nope"})
    assert result["ok"] is False
    assert result["error"]["code"] == "unknown_concept"


def test_invoke_action_blocked(mcp) -> None:
    result = _call(
        mcp, "invoke_action", concept="Playlist", action="rename", key=1, args={"name": "x"}
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "action_needs_approval"


def test_domains_tool(mcp) -> None:
    result = _call(mcp, "ontology_domains")
    assert result["ok"] is True
    assert len(result["data"]["domains"]) == 3


def test_relate_tool(mcp) -> None:
    result = _call(mcp, "relate", concept_a="Customer", concept_b="Genre")
    assert result["ok"] is True
    assert result["data"]["paths"][0]["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]


def test_property_values_tool(mcp) -> None:
    result = _call(mcp, "property_values", concept="Customer", property="country")
    assert result["ok"] is True
    assert result["data"]["values"][0]["value"] == "USA"


def test_sample_tool(mcp) -> None:
    result = _call(mcp, "sample", concept="Customer", limit=2)
    assert result["ok"] is True
    assert len(result["data"]["items"]) == 2


def test_plan_query_tool(mcp) -> None:
    result = _call(mcp, "plan_query", intent="top countries", hints={"concepts": ["Invoice"], "group_by": ["customer.country"], "aggregate": [{"function": "sum", "property": "total"}]})
    assert result["ok"] is True
    assert "candidates" in result["data"]


def test_verify_tool(mcp) -> None:
    result = _call(mcp, "verify", query={"select": "Invoice", "aggregate": [{"function": "count"}]}, claims=[{"path": "count", "op": "=", "value": 412}])
    assert result["ok"] is True
    assert result["data"]["all_true"] is True
