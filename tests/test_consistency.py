"""Cross-surface consistency: demo TOOL_SPECS vs MCP tool input schemas.

The demo agent's tool specs are the one hand-written copy; this test locks
them to the MCP server's introspected schemas so the three surfaces
(REST / MCP / demo) cannot drift.
"""

from __future__ import annotations

import asyncio

import pytest

from ontoda.api.mcp import create_mcp
from ontoda.demo import TOOL_SPECS
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def mcp_schemas(engine):
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine)
    mcp = create_mcp(service)
    tools = asyncio.run(mcp.list_tools())
    return {
        tool.name: set(tool.inputSchema.get("properties", {}).keys())
        for tool in tools
    }


def _demo_schemas() -> dict:
    return {
        spec["function"]["name"]: set(
            spec["function"]["parameters"].get("properties", {}).keys()
        )
        for spec in TOOL_SPECS
    }


def test_demo_params_match_mcp(mcp_schemas) -> None:
    demo = _demo_schemas()
    assert set(demo) == set(mcp_schemas)
    for name in mcp_schemas:
        assert demo[name] == mcp_schemas[name], (
            f"{name}: demo={sorted(demo[name])} vs mcp={sorted(mcp_schemas[name])}"
        )
