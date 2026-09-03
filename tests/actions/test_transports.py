"""Action transport acceptance with independent worker/reviewer credentials."""

import asyncio
import json
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from oda.application.service import OdaService
from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.runtime.tenants import TenantRegistry
from oda.transport.rest.app import create_app


@pytest.fixture
def action_transport(sql_case):
    case = sql_case
    policy = ActionPolicy({case.actor.principal_id: {"Track.increment_price": {"preview", "execute", "status"}}},
                          reviewers={"reviewer"})
    service = OdaService(case.tbox, case.engine, tenant=case.actor.tenant_id,
                        action_actor=case.actor, action_policy=policy)
    registry = TenantRegistry()
    registry.register_service("worker-key", service)
    registry.register_service("reviewer-key", service, actor=ActionActor("tenant-a", "reviewer"))
    return case, service, TestClient(create_app(registry))


def invoke(client, payload, key="worker-key"):
    return client.post("/tools/invoke_action", json=payload, headers={"Authorization": f"Bearer {key}"}).json()


def payload():
    return {"mode": "execute", "concept": "Track", "action": "increment_price", "key": 1,
            "args": {"amount": "0.30"}, "idempotency_key": "rest-price-once"}


def test_rest_approval_roundtrip_uses_trusted_identity(action_transport):
    case, service, client = action_transport
    pending = invoke(client, payload())
    assert pending["ok"] and pending["data"]["status"] == "pending_approval"
    invocation_id = pending["data"]["invocation_id"]
    path = f"/admin/actions/invocations/{invocation_id}"
    assert client.get(path, headers={"Authorization": "Bearer worker-key"}).json()["ok"] is False
    review = client.get(path, headers={"Authorization": "Bearer reviewer-key"}).json()
    assert review["ok"] and review["data"]["requester"] == case.actor.principal_id
    assert "inspection" not in review["data"]
    approved = client.post(path + "/decision", json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-key"}).json()
    assert approved["ok"] and approved["data"]["status"] == "ready"
    assert case.price() == Decimal("0.99")
    status = invoke(client, {"mode": "status", "invocation_id": invocation_id})
    assert status["data"]["status"] == "ready"
    assert case.price() == Decimal("0.99")
    final = invoke(client, {"mode": "execute", "invocation_id": invocation_id})
    assert final["ok"] and final["data"]["status"] == "succeeded"
    assert case.price() == Decimal("1.29")


@pytest.mark.parametrize("override", [{"mode": None}, {"dry_run": None}, {"approval_id": 1},
                                      {"actor": {"principal_id": "reviewer"}}])
def test_rest_rejects_legacy_or_spoofed_action_fields(action_transport, override):
    case, service, client = action_transport
    result = invoke(client, {**payload(), **override})
    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert case.price() == Decimal("0.99")


def test_mcp_and_agent_share_action_request_and_lifecycle(action_transport):
    from oda.transport.mcp import create_mcp
    from oda.agent.tool_runner import _run_tool
    case, service, client = action_transport
    server = create_mcp(service)
    tools = asyncio.run(server.list_tools())
    assert len(tools) == 9
    action = next(tool for tool in tools if tool.name == "invoke_action")
    assert action.inputSchema["required"] == ["mode"]
    result = asyncio.run(server.call_tool("invoke_action", {**payload(), "mode": "preview"}))
    preview = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert preview["ok"] and preview["data"]["status"] == "prepared"
    status = _run_tool(service, "invoke_action", {"mode": "status", "invocation_id": preview["data"]["invocation_id"]})
    assert status["ok"] and status["data"]["status"] == "prepared"
    assert case.price() == Decimal("0.99")


def test_action_status_bypasses_mutation_semaphore(action_transport):
    case, service, client = action_transport
    prepared = invoke(client, {**payload(), "mode": "preview"})["data"]
    with service.admit_tool("invoke_action", mode="execute"), service.admit_tool("invoke_action", mode="execute"):
        status = invoke(client, {"mode": "status", "invocation_id": prepared["invocation_id"]})
    assert status["ok"] and status["data"]["status"] == "prepared"


def test_rest_reviewer_cannot_execute_and_worker_cannot_self_approve(action_transport):
    case, service, client = action_transport
    pending = invoke(client, payload())["data"]
    path = f"/admin/actions/invocations/{pending['invocation_id']}/decision"
    denied = client.post(path, json={"decision": "approve"}, headers={"Authorization": "Bearer worker-key"}).json()
    assert denied["error"]["code"] == "permission_denied"
    result = invoke(client, {"mode": "execute", "invocation_id": pending["invocation_id"]}, key="reviewer-key")
    assert not result["ok"]
    assert case.price() == Decimal("0.99")
    spoofed = client.post(path, json={"decision": "approve", "actor": "reviewer"},
                          headers={"Authorization": "Bearer reviewer-key"}).json()
    assert spoofed["error"]["code"] == "validation_error"


def test_rest_denial_is_terminal_and_replay_never_executes(action_transport):
    case, service, client = action_transport
    pending = invoke(client, payload())["data"]
    denied = client.post(f"/admin/actions/invocations/{pending['invocation_id']}/decision", json={"decision": "deny"},
                         headers={"Authorization": "Bearer reviewer-key"}).json()
    assert denied["data"]["status"] == "denied"
    result = invoke(client, payload())
    assert result["data"]["invocation_id"] == pending["invocation_id"]
    assert result["data"]["status"] == "denied" and result["data"]["approval"]["status"] == "denied"
    assert case.price() == Decimal("0.99")
