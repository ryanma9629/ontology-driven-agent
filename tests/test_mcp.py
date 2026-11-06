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


def test_rule_evaluation_is_not_exposed_over_mcp(mcp) -> None:
    assert "evaluate_rule" not in _tool_names(mcp)


def test_expand_tool(mcp) -> None:
    result = _call(mcp, "get_ontology_entity", concept="Invoice")
    assert result["ok"] is True
    assert "customer" in result["data"]["concept"]["links"]
    assert result["data"]["concept"]["query_context"]["from"] == "FROM Invoice AS invoice"


def test_modeled_sql_recipe_tool(mcp) -> None:
    result = _call(mcp, "get_modeled_sql_recipe", recipe="exists", root_model="Invoice")
    assert result["ok"] is True
    assert result["data"]["recipe"] == "exists"
    assert "WHERE EXISTS" in result["data"]["template"]
    assert result["data"]["evidence_requirements"][0]["tool"] == "get_ontology_entity"


def test_modeled_sql_recipe_tool_accepts_a_public_link_path(mcp) -> None:
    result = _call(
        mcp,
        "get_modeled_sql_recipe",
        recipe="grouped_aggregate",
        root_model="Customer",
        link_path=["invoices", "lines", "track", "album", "artist"],
    )

    assert result["ok"] is True
    assert result["data"]["path_context"]["target_model"] == "Artist"
    assert "customer.invoices = invoice" in result["data"]["template"]


def test_modeled_sql_recipe_tool_returns_a_bounded_segment_plan(mcp) -> None:
    result = _call(
        mcp,
        "get_modeled_sql_recipe",
        recipe="segmented_aggregate",
        root_model="Customer",
        link_path=["invoices", "lines", "track", "genre"],
    )

    assert result["ok"] is True
    assert result["data"]["stages"][0]["max_result_rows"] == 10
    assert result["data"]["stages"][1]["max_segments"] == 3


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
    result = _call(
        mcp,
        "query_abox",
        sql="SELECT e.employee_id AS employee_id FROM Employee AS e LIMIT 20",
        parameters={},
    )
    assert result["ok"] is True
    assert len(result["data"]["items"]) == 8


def test_query_tool_executes_preflight_id_without_repeating_sql(mcp) -> None:
    validated = _call(
        mcp, "query_abox", sql="SELECT e.employee_id AS employee_id FROM Employee AS e LIMIT 1",
        mode="validate",
    )
    assert validated["ok"] is True
    executed = _call(mcp, "query_abox", preflight_id=validated["data"]["preflight_id"])
    assert executed["ok"] is True
    assert len(executed["data"]["items"]) == 1


def test_mcp_normalizes_query_arguments_with_the_canonical_contract() -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def query(self, sql, parameters, *, digest=True, include_refs=False, mode="execute", expected_schema_ver=None):
            assert sql == "SELECT t.track_id AS track_id FROM Track AS t LIMIT 1"
            assert parameters == {}
            assert digest is True
            assert include_refs is False
            assert mode == "execute" and expected_schema_ver is None
            return {"items": [], "truncated": False, "metadata": {
                "schema_ver": "test", "columns": [{"name": "track_id", "type": "int"}],
                "effective_limit": 1, "truncation_reasons": [], "reference_level": "none",
            }}

    result = _call(
        create_mcp(Service()),
        "query_abox",
        sql="SELECT t.track_id AS track_id FROM Track AS t LIMIT 1",
        parameters={},
    )
    assert result["ok"] is True and result["data"]["items"] == []
    assert "digest" not in result["data"] and "ref" not in result["data"]


def test_query_error_envelope(mcp) -> None:
    result = _call(
        mcp,
        "query_abox",
        sql="SELECT n.value AS value FROM Nope AS n LIMIT 1",
        parameters={},
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"


def test_invoke_action_blocked(mcp) -> None:
    result = _call(
        mcp, "invoke_action", mode="execute", concept="Playlist", action="rename", key=1, args={"name": "x"}, idempotency_key="denied-mcp"
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "permission_denied"


def test_domains_tool(mcp) -> None:
    result = _call(mcp, "list_ontology_entities", include_domains=True)
    assert result["ok"] is True
    assert len(result["data"]["domains"]) == 3


def test_relate_tool(mcp) -> None:
    result = _call(mcp, "find_entity_paths", concept_a="Customer", concept_b="Genre")
    assert result["ok"] is True
    assert result["data"]["paths"][0]["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]
    assert result["data"]["paths"][0]["query_context"]["from_and_joins"].startswith("FROM Customer AS customer")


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


def test_mcp_exposes_nine_public_tools(mcp) -> None:
    assert len(_tool_names(mcp)) == 9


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
