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
                        action_actor=case.actor, action_policy=policy,
                        require_employee_for_writes=False)
    registry = TenantRegistry()
    registry.register_service("worker-key", service)
    registry.register_service("reviewer-key", service, actor=ActionActor("tenant-a", "reviewer"))
    return case, service, TestClient(create_app(registry))


def invoke(client, payload, key="worker-key"):
    return client.post("/tools/invoke_action", json=payload, headers={"Authorization": f"Bearer {key}"}).json()


def payload():
    return {"mode": "execute", "concept": "Track", "action": "increment_price", "key": 1,
            "args": {"amount": "0.30"}, "idempotency_key": "rest-price-once"}


def test_public_entry_points_reject_service_owned_writes_even_if_embedded_service_allows_them(action_transport):
    from oda.agent.tool_runner import _run_tool
    from oda.transport.mcp import create_mcp

    case, service, client = action_transport
    preview = {**payload(), "mode": "preview"}
    rest = invoke(client, preview)
    assert rest["error"]["code"] == "permission_denied"
    called = asyncio.run(create_mcp(service).call_tool("invoke_action", preview))
    mcp = called[1] if isinstance(called, tuple) else json.loads(called[0].text)
    assert mcp["error"]["code"] == "permission_denied"
    agent = _run_tool(service, "invoke_action", preview)
    assert agent["error"]["code"] == "permission_denied"
    assert case.price() == Decimal("0.99")


def test_public_review_route_rejects_legacy_service_key_decision(action_transport):
    case, service, client = action_transport
    pending = service.invoke_action(**payload())
    assert pending["status"] == "pending_approval"
    denied = client.post(
        f"/admin/actions/invocations/{pending['invocation_id']}/decision",
        json={"decision": "approve"}, headers={"Authorization": "Bearer reviewer-key"},
    ).json()
    assert denied["error"]["code"] == "permission_denied"
    assert service.invoke_action(mode="status", invocation_id=pending["invocation_id"])["status"] == "pending_approval"
    assert case.price() == Decimal("0.99")


@pytest.mark.parametrize("override", [{"mode": None}, {"dry_run": None}, {"approval_id": 1},
                                      {"actor": {"principal_id": "reviewer"}}])
def test_rest_rejects_legacy_or_spoofed_action_fields(action_transport, override):
    case, service, client = action_transport
    result = invoke(client, {**payload(), **override})
    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert case.price() == Decimal("0.99")


def test_action_status_bypasses_mutation_semaphore(action_transport):
    case, service, client = action_transport
    prepared = service.invoke_action(**{**payload(), "mode": "preview"})
    with service.admit_tool("invoke_action", mode="execute"), service.admit_tool("invoke_action", mode="execute"):
        status = invoke(client, {"mode": "status", "invocation_id": prepared["invocation_id"]})
    assert status["ok"] and status["data"]["status"] == "prepared"
