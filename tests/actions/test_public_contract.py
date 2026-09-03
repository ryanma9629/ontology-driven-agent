"""Contract parity and safe discovery need no database or LLM."""

import asyncio
import json

import pytest

from oda.abox.actions.contracts import InvokeActionRequest
from oda.transport.mcp import create_mcp
from oda.transport.rest.contracts import contract_by_name, contract_input_schema


@pytest.mark.parametrize("payload", [
    {}, {"mode": None}, {"mode": "status", "invocation_id": None},
    {"mode": "preview", "concept": "Track", "action": "rename", "dry_run": None},
    {"mode": "preview", "concept": "Track", "action": "rename", "actor": None},
    {"mode": "status", "invocation_id": "79b2f2a4-f432-4ea6-8936-f307940601ce", "args": None},
])
def test_mcp_and_demo_reject_invalid_raw_arguments_without_dispatch(payload):
    from oda.agent.tool_runner import _run_tool
    # Any unexpected service access fails: validation must precede admission.
    service = object()
    server = create_mcp(service)
    result = asyncio.run(server.call_tool("invoke_action", payload))
    outcome = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert outcome["ok"] is False
    assert outcome["error"]["code"] == "validation_error"
    assert _run_tool(service, "invoke_action", payload)["error"]["code"] == "validation_error"


def test_action_schema_is_shared_and_annotations_do_not_claim_read_only():
    server = create_mcp(object())
    tool = next(tool for tool in asyncio.run(server.list_tools()) if tool.name == "invoke_action")
    assert tool.inputSchema == InvokeActionRequest.model_json_schema()
    assert tool.inputSchema == contract_input_schema(contract_by_name("invoke_action"))
    assert tool.annotations.readOnlyHint is False
    assert tool.annotations.idempotentHint is False
    assert "ActionResult" in tool.outputSchema["$defs"]
