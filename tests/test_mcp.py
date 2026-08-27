"""Tests for the MCP transport: the public ontology service tools via FastMCP."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager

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


def test_public_tools_registered_match_the_canonical_mcp_registry(mcp) -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    assert _tool_names(mcp) == {
        contract.name for contract in TOOL_CONTRACTS if contract.mcp_exposed
    }


def test_recall_tool(mcp) -> None:
    result = _call(mcp, "find_ontology_entities", query="bill")
    assert result["ok"] is True
    assert result["data"]["cards"][0]["name"] == "Invoice"


def test_recall_tool_exposes_and_forwards_rule_kinds() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def recall(self, query, **kwargs):
            assert query == "eligibility"
            assert kwargs["kinds"] == ["rule"]
            return {"cards": []}

    result = _call(create_mcp(Service()), "find_ontology_entities", query="eligibility", kinds=["rule"])
    assert result == {"ok": True, "data": {"cards": []}}


def test_evaluate_rule_tool_uses_standard_envelope_and_admission() -> None:
    admitted: list[str] = []

    class Service:
        @contextmanager
        def admit_tool(self, tool):
            admitted.append(tool)
            yield

        def evaluate_rule(self, **kwargs):
            assert kwargs == {
                "rule": "EligibleCustomer",
                "inputs": {},
                "subjects": None,
                "limit": None,
                "cursor": None,
                "include_evidence": True,
                "explain": False,
            }
            return {"rule": "EligibleCustomer", "matches": []}

    result = _call(create_mcp(Service()), "evaluate_rule", rule="EligibleCustomer")
    assert result == {"ok": True, "data": {"rule": "EligibleCustomer", "matches": []}}
    assert admitted == ["evaluate_rule"]


def test_expand_tool(mcp) -> None:
    result = _call(mcp, "get_ontology_entity", concept="Invoice")
    assert result["ok"] is True
    assert "customer" in result["data"]["concept"]["links"]


def test_expand_tool_exposes_and_forwards_kind() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def expand(self, concept, kind=None):
            assert (concept, kind) == ("EligibleCustomer", "rule")
            return {"concept": {"name": concept, "kind": kind}}

    result = _call(create_mcp(Service()), "get_ontology_entity", concept="EligibleCustomer", kind="rule")
    assert result == {
        "ok": True,
        "data": {"concept": {"name": "EligibleCustomer", "kind": "rule"}},
    }


def test_query_tool(mcp) -> None:
    result = _call(mcp, "query_abox", query={"select": "Employee"})
    assert result["ok"] is True
    assert len(result["data"]["items"]) == 8


def test_mcp_normalizes_query_arguments_with_the_canonical_contract() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def query(self, query, *, cursor=None, digest=True, include_refs=False):
            assert query["limit"] == 100
            assert query["where"] == {}
            assert digest is True
            assert include_refs is False
            return {"items": []}

    result = _call(create_mcp(Service()), "query_abox", query={"select": "Track"})
    assert result == {"ok": True, "data": {"items": []}}


def test_query_error_envelope(mcp) -> None:
    result = _call(mcp, "query_abox", query={"select": "Nope"})
    assert result["ok"] is False
    assert result["error"]["code"] == "unknown_concept"


def test_invoke_action_blocked(mcp) -> None:
    result = _call(
        mcp, "invoke_action", concept="Playlist", action="rename", key=1, args={"name": "x"}
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "action_needs_approval"


def test_domains_tool(mcp) -> None:
    result = _call(mcp, "list_ontology_entities", include_domains=True)
    assert result["ok"] is True
    assert len(result["data"]["domains"]) == 3


def test_relate_tool(mcp) -> None:
    result = _call(mcp, "find_entity_paths", concept_a="Customer", concept_b="Genre")
    assert result["ok"] is True
    assert result["data"]["paths"][0]["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]


def test_relate_tool_exposes_and_forwards_collision_kinds() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def relate(self, concept_a, concept_b, kind_a=None, kind_b=None):
            assert (concept_a, concept_b, kind_a, kind_b) == (
                "EligibleCustomer", "Customer", "rule", "object_type"
            )
            return {"paths": []}

    result = _call(
        create_mcp(Service()),
        "find_entity_paths",
        concept_a="EligibleCustomer",
        concept_b="Customer",
        kind_a="rule",
        kind_b="object_type",
    )

    assert result == {"ok": True, "data": {"paths": []}}


def test_inspect_abox_values_tool(mcp) -> None:
    result = _call(mcp, "inspect_abox", mode="values", concept="Customer", property="country")
    assert result["ok"] is True
    assert result["data"]["values"][0]["value"] == "USA"


def test_inspect_abox_sample_tool(mcp) -> None:
    result = _call(mcp, "inspect_abox", mode="sample", concept="Customer", limit=2)
    assert result["ok"] is True
    assert len(result["data"]["items"]) == 2


def test_plan_abox_query_tool(mcp) -> None:
    result = _call(mcp, "plan_abox_query", intent="top countries", hints={"concepts": ["Invoice"], "group_by": ["customer.country"], "aggregate": [{"function": "sum", "property": "total"}]})
    assert result["ok"] is True
    assert "candidates" in result["data"]


def test_list_ontology_entities_tool_exposes_and_forwards_kind() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def list_ontology_entities(self, domain=None, kind=None):
            assert (domain, kind) == ("sales", "rule")
            return {"concepts": []}

    result = _call(create_mcp(Service()), "list_ontology_entities", domain="sales", kind="rule")
    assert result == {"ok": True, "data": {"concepts": []}}
