"""Cross-surface consistency smoke test for Demo and MCP input names.

The authoritative schema comparison is in ``test_tool_contracts``. This
legacy transport test keeps exercising FastMCP introspection alongside the
Demo Agent's registry-derived function specs.
"""

from __future__ import annotations

import asyncio

import pytest

from oda.transport.mcp import create_mcp
from oda.agent import TOOL_SPECS
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def mcp_schemas(engine):
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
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
