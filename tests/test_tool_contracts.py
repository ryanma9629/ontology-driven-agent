"""Canonical agent-facing tool contract tests."""

from __future__ import annotations

import json
import asyncio
from pathlib import Path
from typing import get_type_hints


def test_registry_has_canonical_tools_and_complete_agent_metadata() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS, validate_contracts

    validate_contracts()

    names = [contract.name for contract in TOOL_CONTRACTS]
    assert names == [
        "find_ontology_entities", "get_ontology_entity", "get_modeled_sql_recipe", "query_abox", "invoke_action",
        "find_entity_paths", "inspect_abox",
        "find_properties", "list_ontology_entities",
    ]
    for contract in TOOL_CONTRACTS:
        assert contract.rest_path == f"/tools/{contract.name}"
        assert contract.summary and contract.when_to_use and contract.output_description
        assert contract.error_codes and contract.mcp_exposed and contract.demo_exposed


def test_contract_input_schema_comes_from_the_rest_request_model() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS, contract_input_schema

    recall = next(contract for contract in TOOL_CONTRACTS if contract.name == "find_ontology_entities")
    schema = contract_input_schema(recall)
    assert schema["required"] == ["query"]
    assert schema["properties"]["top_k"]["anyOf"][0]["type"] == "integer"
    assert schema["properties"]["kinds"]["anyOf"][0]["items"]["enum"] == [
        "object_type", "rule"
    ]

    inspect = next(contract for contract in TOOL_CONTRACTS if contract.name == "inspect_abox")
    inspect_schema = contract_input_schema(inspect)
    assert inspect_schema["required"] == ["mode", "concept"]
    assert inspect_schema["properties"]["mode"]["enum"] == ["sample", "stats", "values"]

    browse = next(contract for contract in TOOL_CONTRACTS if contract.name == "list_ontology_entities")
    browse_schema = contract_input_schema(browse)
    assert browse_schema["properties"]["include_domains"]["default"] is False

    query = next(contract for contract in TOOL_CONTRACTS if contract.name == "query_abox")
    query_schema = contract_input_schema(query)
    assert "sql" not in query_schema.get("required", [])
    assert set(query_schema["properties"]) == {
        "sql", "parameters", "digest", "include_refs", "mode", "expected_schema_ver", "preflight_id",
    }

    recipe = next(contract for contract in TOOL_CONTRACTS if contract.name == "get_modeled_sql_recipe")
    recipe_schema = contract_input_schema(recipe)
    assert recipe_schema["required"] == ["recipe", "root_model"]
    assert recipe_schema["properties"]["recipe"]["enum"] == [
        "row_lookup", "grouped_aggregate", "ranked_aggregate", "multi_model_aggregate",
        "segmented_aggregate", "exists", "not_exists",
    ]
    assert recipe_schema["properties"]["link_path"]["anyOf"][0]["items"]["type"] == "string"


def test_query_contract_documents_retained_modeled_sql_execution_errors() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    query = next(contract for contract in TOOL_CONTRACTS if contract.name == "query_abox")

    assert {"query_execution_error", "schema_drift", "timeout", "db_error"} <= set(
        query.error_codes
    )


def test_rule_evaluation_is_not_a_public_tool() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    assert "evaluate_rule" not in {contract.name for contract in TOOL_CONTRACTS}


def test_registry_has_nine_tools() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    assert len(TOOL_CONTRACTS) == 9


def test_rule_aware_discovery_contract_metadata_describes_ontology_kinds() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS, demo_tool_specs

    contracts = {contract.name: contract for contract in TOOL_CONTRACTS}
    descriptions = {
        item["function"]["name"]: item["function"]["description"]
        for item in demo_tool_specs()
    }

    for name in ("get_ontology_entity", "list_ontology_entities"):
        assert "Rule" in contracts[name].summary
        assert "object type" in contracts[name].summary.lower()
        assert "Rule" in descriptions[name]

    assert "ambiguous_concept" in contracts["get_ontology_entity"].error_codes
    assert "ambiguous_concept" in contracts["find_entity_paths"].error_codes
    assert "object type" in contracts["find_entity_paths"].summary.lower()


def test_rendered_contract_artifacts_are_deterministic_and_safe() -> None:
    from oda.transport.rest.contracts import (
        TOOL_CONTRACTS,
        render_tool_contracts_json,
        render_tools_markdown,
    )

    markdown = render_tools_markdown()
    encoded = render_tool_contracts_json()
    payload = json.loads(encoded)

    assert markdown.startswith("# ODA agent tool reference")
    assert encoded == render_tool_contracts_json()
    assert payload["version"] == 1
    assert [item["name"] for item in payload["tools"]] == [
        contract.name for contract in TOOL_CONTRACTS
    ]
    assert "postgresql" not in encoded.lower()


def test_query_contract_contains_agent_facing_modeled_sql_examples() -> None:
    from oda.transport.rest.contracts import render_tool_contracts_json, render_tools_markdown

    markdown = render_tools_markdown()
    payload = json.loads(render_tool_contracts_json())
    tools = {item["name"]: item for item in payload["tools"]}

    query_examples = tools["query_abox"]["examples"]
    assert len(query_examples) >= 3

    encoded_examples = json.dumps(query_examples, ensure_ascii=False)
    for snippet in ("SELECT", "parameters", "WITH", "LIMIT"):
        assert snippet in encoded_examples
        assert snippet in markdown


def test_query_contract_documents_portable_modeled_sql_repair_recipes() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    query = next(contract for contract in TOOL_CONTRACTS if contract.name == "query_abox")
    guidance = query.when_to_use

    for snippet in (
        "COUNT(*)",
        "EXTRACT(YEAR FROM",
        "CTE-to-CTE Derived Relation",
        "CAST('2025-01-01' AS DATE)",
        "LIMIT <= 100",
    ):
        assert snippet in guidance


def test_modeled_sql_contract_examples_validate_against_chinook_catalog() -> None:
    from oda.abox.modeled_sql.catalog import compile_semantic_catalog
    from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
    from oda.runtime.config import DEFAULT_CONFIG
    from oda.tbox.loader import load_tbox
    from oda.transport.rest.contracts import TOOL_CONTRACTS

    catalog = compile_semantic_catalog(
        load_tbox("examples/chinook/tbox.yaml"), "contract-test"
    )
    contract = next(item for item in TOOL_CONTRACTS if item.name == "query_abox")
    for example in contract.examples:
        request = example["input"]
        parse_and_validate_modeled_sql(
            request["sql"], request["parameters"], catalog, DEFAULT_CONFIG.query
        )


def test_demo_tool_descriptions_include_modeled_sql_examples_for_the_model() -> None:
    from oda.transport.rest.contracts import demo_tool_specs

    descriptions = {
        item["function"]["name"]: item["function"]["description"]
        for item in demo_tool_specs()
    }
    query_description = descriptions["query_abox"]

    for snippet in ("Modeled SQL", "SELECT", "parameters", "CTE"):
        assert snippet in query_description
    assert '"input"' not in query_description
    assert '"notes"' not in query_description
    assert "Call arguments:" in query_description


def test_demo_tool_specs_are_derived_from_every_demo_contract() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS, demo_tool_specs
    from oda.agent import TOOL_SPECS

    assert TOOL_SPECS == demo_tool_specs()
    assert [item["function"]["name"] for item in TOOL_SPECS] == [
        contract.name for contract in TOOL_CONTRACTS if contract.demo_exposed
    ]


def test_docs_sync_then_check_generates_both_contract_artifacts(tmp_path: Path) -> None:
    from oda.transport.rest.contracts import check_artifacts, sync_artifacts
    from oda.transport.cli.main import main

    assert main(["docs", "sync", "--root", str(tmp_path)]) == 0
    assert (tmp_path / "docs/TOOLS.md").exists()
    assert (tmp_path / "docs/generated/tool-contracts.json").exists()
    assert check_artifacts(tmp_path) == []
    assert main(["docs", "check", "--root", str(tmp_path)]) == 0
    assert len(sync_artifacts(tmp_path)) == 2


def test_docs_check_reports_a_manually_stale_artifact(tmp_path: Path, capsys) -> None:
    from oda.transport.rest.contracts import sync_artifacts
    from oda.transport.cli.main import main

    sync_artifacts(tmp_path)
    (tmp_path / "docs/TOOLS.md").write_text("manual edit\n", encoding="utf-8")

    assert main(["docs", "check", "--root", str(tmp_path)]) == 1
    assert "docs/TOOLS.md" in capsys.readouterr().err


def test_registry_matches_rest_request_models_and_public_routes() -> None:
    from fastapi.routing import APIRoute

    from oda.transport.rest.app import create_app
    from oda.transport.rest.contracts import TOOL_CONTRACTS
    from oda.runtime.tenants import TenantRegistry

    routes = {
        route.path: route
        for route in create_app(TenantRegistry()).routes
        if isinstance(route, APIRoute) and route.path.startswith("/tools/")
    }
    assert set(routes) == {contract.rest_path for contract in TOOL_CONTRACTS}
    for contract in TOOL_CONTRACTS:
        hints = get_type_hints(routes[contract.rest_path].endpoint)
        request_models = [
            annotation
            for annotation in hints.values()
            if isinstance(annotation, type) and hasattr(annotation, "model_json_schema")
        ]
        assert request_models == ([] if contract.input_model is None else [contract.input_model])


def test_registry_matches_mcp_public_tool_names() -> None:
    from oda.transport.rest.contracts import TOOL_CONTRACTS
    from oda.transport.mcp import create_mcp

    tools = asyncio.run(create_mcp(None).list_tools())
    from oda.transport.rest.contracts import demo_tool_specs

    descriptions = {spec["function"]["name"]: spec["function"]["description"] for spec in demo_tool_specs()}
    assert {tool.name: tool.description for tool in tools} == descriptions
    assert {tool.name for tool in tools} == {
        contract.name for contract in TOOL_CONTRACTS if contract.mcp_exposed
    }
