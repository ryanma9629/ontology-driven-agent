"""Protected Action lifecycle over public Streamable HTTP MCP."""

from __future__ import annotations

import asyncio
from decimal import Decimal
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

import httpx
import pytest
import yaml
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from oda.application.service import OdaService
from oda.abox.actions.policy import ActionPolicy
from oda.runtime.action_auth import EnterpriseActionAuth
from oda.runtime.tenants import TenantConfig, TenantRegistry, action_policy
from oda.tbox.loader import load_tbox
from oda.transport.mcp import create_mcp
from oda.transport.rest.app import create_app


@pytest.fixture
def protected_mcp(action_engine):
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Chinook SQL Action inspection requires PostgreSQL")
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA chinook")
        conn.exec_driver_sql("CREATE TABLE chinook.track (track_id INTEGER PRIMARY KEY, unit_price NUMERIC(10,2))")
        conn.exec_driver_sql("INSERT INTO chinook.track VALUES (1, 0.99)")

    claims = {
        "active": True, "iss": "https://identity.test", "aud": "oda-service",
        "exp": 4102444800, "sub": "zhang", "client_id": "agent-a", "tenant_id": "tenant-a",
    }
    permission = {"allow": True}

    def enterprise(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/introspect":
            if request.content == b"token=reviewer-token":
                return httpx.Response(200, json={**claims, "sub": "li", "client_id": "review-app"})
            if request.content == b"token=second-agent-token":
                return httpx.Response(200, json={**claims, "client_id": "agent-b"})
            if request.content == b"token=other-employee-token":
                return httpx.Response(200, json={**claims, "sub": "li", "client_id": "agent-b"})
            if request.content == b"token=other-tenant-token":
                return httpx.Response(200, json={**claims, "tenant_id": "tenant-b", "client_id": "agent-b"})
            if request.content == b"token=ungranted-agent-token":
                return httpx.Response(200, json={**claims, "client_id": "agent-c"})
            if request.content != b"token=employee-token":
                return httpx.Response(200, json={"active": False})
            return httpx.Response(200, json=claims)
        if request.url.path == "/authorize":
            return httpx.Response(200, json=permission)
        raise AssertionError("Unexpected enterprise endpoint")

    config = TenantConfig(
        tenant_id="tenant-a", tbox_path="examples/chinook/tbox.yaml", dsn="unused", api_key="worker-key",
        require_employee_for_writes=True,
        action_client_grants={
            "agent-a": {"Track.set_unit_price": ("preview", "execute", "status")},
            "agent-b": {"Track.set_unit_price": ("preview", "execute", "status")},
        },
        preauthorized_actions=("Track.set_unit_price",),
    )
    service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), action_engine, tenant="tenant-a",
        require_employee_for_writes=True, action_policy=action_policy(config),
    )
    auth = EnterpriseActionAuth(
        issuer="https://identity.test", audience="oda-service",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    )
    server = create_mcp(service, employee_auth=auth, resource_server_url="https://localhost:8001/mcp",
                        service_api_key="worker-key")
    return server.streamable_http_app(), action_engine, claims, permission, auth


async def _call_tool(app, token, name, arguments):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://localhost:8001",
        headers={"Authorization": f"Bearer {token}"},
    ) as http_client:
        async with streamable_http_client("https://localhost:8001/mcp", http_client=http_client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.call_tool(name, arguments)
                return result.structuredContent or json.loads(result.content[0].text)


async def _call_action(app, token, arguments):
    return await _call_tool(app, token, "invoke_action", arguments)


def test_employee_prepares_and_executes_chinook_write_over_http_mcp(protected_mcp):
    app, engine, _, _, _ = protected_mcp
    async def scenario():
        async with app.router.lifespan_context(app):
            prepared = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "mcp-price-once",
            })
            assert prepared["ok"] is True
            assert prepared["data"]["status"] == "prepared"
            with engine.connect() as conn:
                assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")
            return await _call_action(app, "employee-token", {
                "mode": "execute", "invocation_id": prepared["data"]["invocation_id"],
            })

    executed = asyncio.run(scenario())
    assert executed["ok"] is True
    assert executed["data"]["status"] == "succeeded"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("1.29")


def test_second_granted_agent_resumes_employee_invocation_and_preserves_audit(protected_mcp):
    app, engine, _, _, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            prepared = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "two-agent-price",
            })
            invocation_id = prepared["data"]["invocation_id"]
            status = await _call_action(app, "second-agent-token", {
                "mode": "status", "invocation_id": invocation_id,
            })
            executed = await _call_action(app, "second-agent-token", {
                "mode": "execute", "invocation_id": invocation_id,
            })
            replayed = await _call_action(app, "second-agent-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "two-agent-price",
            })
            return invocation_id, status, executed, replayed

    invocation_id, status, executed, replayed = asyncio.run(scenario())
    assert status["data"]["status"] == "prepared"
    assert executed["data"]["status"] == "succeeded"
    assert replayed["data"]["invocation_id"] == invocation_id
    assert "second-agent-token" not in str((status, executed, replayed))
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("1.29")
        invocation = conn.exec_driver_sql(
            "SELECT principal_id, calling_principal_id FROM oda.action_invocations WHERE invocation_id = %s",
            (invocation_id,),
        ).one()
        claimed = conn.exec_driver_sql(
            "SELECT detail FROM oda.action_invocation_events WHERE invocation_id = %s AND detail->>'event' = 'claimed'",
            (invocation_id,),
        ).scalar_one()
        assert invocation.calling_principal_id == "agent-a"
        assert "zhang" in invocation.principal_id
        assert claimed["executing_calling_principal"] == "agent-b"
        assert "token" not in str(claimed)
        assert conn.exec_driver_sql(
            "SELECT count(*) FROM oda.action_invocation_events WHERE invocation_id = %s AND detail->>'event' = 'claimed'",
            (invocation_id,),
        ).scalar_one() == 1


@pytest.mark.parametrize("token", [
    "other-employee-token", "other-tenant-token", "ungranted-agent-token",
])
def test_other_identity_cannot_inspect_or_execute_employee_invocation(protected_mcp, token):
    app, engine, _, _, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            prepared = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "private-price",
            })
            invocation_id = prepared["data"]["invocation_id"]
            status = await _call_action(app, token, {"mode": "status", "invocation_id": invocation_id})
            execute = await _call_action(app, token, {"mode": "execute", "invocation_id": invocation_id})
            return status, execute

    status, execute = asyncio.run(scenario())
    assert status["ok"] is False
    assert execute["ok"] is False
    assert status["error"]["code"] in {"not_found", "permission_denied"}
    assert execute["error"]["code"] in {"not_found", "permission_denied"}
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")


@pytest.mark.parametrize("credential", [None, "forged-token", "expired", "wrong-audience"])
def test_http_mcp_rejects_missing_or_invalid_employee_credential_before_tool_dispatch(protected_mcp, credential):
    app, engine, claims, _, _ = protected_mcp
    if credential == "expired":
        claims["exp"] = 1
    elif credential == "wrong-audience":
        claims["aud"] = "another-service"
    token = "employee-token" if credential in {"expired", "wrong-audience"} else credential

    async def scenario():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://localhost:8001") as client:
                response = await client.post("/mcp", json={
                    "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                        "name": "invoke_action", "arguments": {
                            "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                            "args": {"unit_price": "1.29"}, "idempotency_key": "rejected-price",
                        },
                    },
                }, headers={"Accept": "application/json, text/event-stream",
                            **({"Authorization": f"Bearer {token}"} if token else {})})
                return response.status_code, response.headers.get("www-authenticate", "")

    status, challenge = asyncio.run(scenario())
    assert status == 401
    assert 'resource_metadata="https://localhost:8001/.well-known/oauth-protected-resource/mcp"' in challenge
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")


def test_http_mcp_advertises_enterprise_authorization_server(protected_mcp):
    app, _, _, _, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://localhost:8001") as client:
                response = await client.get("/.well-known/oauth-protected-resource/mcp")
                return response.status_code, response.json()

    status, metadata = asyncio.run(scenario())
    assert status == 200
    assert metadata["resource"] == "https://localhost:8001/mcp"
    assert metadata["authorization_servers"] == ["https://identity.test/"]


def test_http_mcp_rechecks_employee_permission_and_rejects_model_authored_identity(protected_mcp):
    app, engine, _, permission, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            spoofed = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "spoofed-price",
                "credentials": "worker-key", "principal_id": "admin",
            })
            permission["allow"] = False
            denied = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "denied-price",
            })
            return spoofed, denied

    spoofed, denied = asyncio.run(scenario())
    assert spoofed["ok"] is False
    assert denied["ok"] is False
    assert denied["error"]["code"] == "permission_denied"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")


def test_service_key_retains_mcp_read_access_but_cannot_write(protected_mcp):
    app, engine, _, _, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            concepts = await _call_tool(app, "worker-key", "list_ontology_entities", {"kind": "object_type"})
            denied = await _call_action(app, "worker-key", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "service-key-price",
            })
            return concepts, denied

    concepts, denied = asyncio.run(scenario())
    assert concepts["ok"] is True
    assert denied["ok"] is False
    assert denied["error"]["code"] == "permission_denied"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")


@pytest.mark.parametrize("change", ["revoked", "other_tenant", "ungranted_client"])
def test_http_mcp_reauthorizes_employee_before_execution(protected_mcp, change):
    app, engine, claims, permission, _ = protected_mcp

    async def scenario():
        async with app.router.lifespan_context(app):
            prepared = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "reauthorize-price",
            })
            assert prepared["data"]["status"] == "prepared"
            if change == "revoked":
                permission["allow"] = False
            elif change == "other_tenant":
                claims["tenant_id"] = "tenant-b"
            else:
                claims["client_id"] = "ungranted-agent"
            return await _call_action(app, "employee-token", {
                "mode": "execute", "invocation_id": prepared["data"]["invocation_id"],
            })

    denied = asyncio.run(scenario())
    assert denied["ok"] is False
    assert denied["error"]["code"] in {"permission_denied", "not_found"}
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")


def test_mcp_pending_review_can_be_approved_over_rest_then_executed_over_mcp(protected_mcp):
    _, engine, _, _, auth = protected_mcp
    service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), engine, tenant="tenant-a",
        require_employee_for_writes=True,
        action_policy=ActionPolicy(client_grants={
            "agent-a": {"Track.set_unit_price": {"preview", "execute", "status"}},
        }, review_separation_of_duties={"Track.set_unit_price"}),
    )
    registry = TenantRegistry(employee_auth=auth)
    registry.register_service("worker-key", service)
    rest = TestClient(create_app(registry))
    app = create_mcp(service, employee_auth=auth, resource_server_url="https://localhost:8001/mcp",
                     service_api_key="worker-key").streamable_http_app()

    async def scenario():
        async with app.router.lifespan_context(app):
            prepared = await _call_action(app, "employee-token", {
                "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
                "args": {"unit_price": "1.29"}, "idempotency_key": "cross-transport-review",
            })
            invocation_id = prepared["data"]["invocation_id"]
            pending = await _call_action(app, "employee-token", {
                "mode": "execute", "invocation_id": invocation_id,
            })
            assert pending["data"]["status"] == "pending_approval"
            reviewed = rest.post(f"/admin/actions/invocations/{invocation_id}/decision",
                                 json={"decision": "approve"},
                                 headers={"Authorization": "Bearer reviewer-token"}).json()
            assert reviewed["data"]["status"] == "ready"
            with engine.connect() as conn:
                assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")
            return await _call_action(app, "employee-token", {
                "mode": "execute", "invocation_id": invocation_id,
            })

    executed = asyncio.run(scenario())
    assert executed["data"]["status"] == "succeeded"
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("1.29")


def test_tenant_cli_serves_protected_http_mcp_discovery(protected_mcp, tmp_path):
    _, engine, _, _, _ = protected_mcp
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    tenants_path = tmp_path / "tenants.yaml"
    tenants_path.write_text(yaml.safe_dump({"tenants": {"tenant-a": {
        "tbox": str(Path("examples/chinook/tbox.yaml").resolve()),
        "dsn": engine.url.render_as_string(hide_password=False),
        "api_key": "worker-key", "require_employee_for_writes": True,
        "action_client_grants": {"agent-a": {"Track.set_unit_price": ["preview", "execute", "status"]}},
        "preauthorized_actions": ["Track.set_unit_price"],
    }}}))
    environment = {**os.environ,
                   "ODA_TENANTS": str(tenants_path),
                   "ODA_MCP_RESOURCE_URL": f"https://localhost:{port}/mcp",
                   "ODA_ACTION_AUTH_ISSUER": "https://identity.test",
                   "ODA_ACTION_AUTH_AUDIENCE": "oda-service",
                   "ODA_ACTION_AUTH_INTROSPECTION_URL": "https://identity.test/introspect",
                   "ODA_ACTION_AUTH_PERMISSION_URL": "https://identity.test/authorize",
                   "ODA_ACTION_AUTH_CLIENT_ID": "oda",
                   "ODA_ACTION_AUTH_CLIENT_SECRET": "secret",
                   "ODA_ACTION_AUTH_PERMISSION_TOKEN": "pdp-secret"}
    process = subprocess.Popen(
        [str(Path(sys.executable).parent / "oda"), "mcp", "--transport", "streamable-http",
         "--tenant", "tenant-a", "--host", "127.0.0.1", "--port", str(port)],
        env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(f"MCP server exited: {process.stderr.read().decode()}")
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/.well-known/oauth-protected-resource/mcp",
                                     timeout=0.5)
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            pytest.fail("MCP server did not start")
        assert response.status_code == 200
        assert response.json()["resource"] == f"https://localhost:{port}/mcp"
        refused = httpx.post(f"http://127.0.0.1:{port}/mcp", json={"jsonrpc": "2.0", "id": 1,
                              "method": "tools/list", "params": {}}, timeout=2)
        assert refused.status_code == 401
    finally:
        process.terminate()
        process.wait(timeout=5)
        process.stderr.close()


def test_read_only_tenant_cli_starts_http_mcp_without_enterprise_auth(action_engine, tmp_path):
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Tenant CLI requires PostgreSQL")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    tenants_path = tmp_path / "tenants.yaml"
    tenants_path.write_text(yaml.safe_dump({"tenants": {"tenant-a": {
        "tbox": str(Path("examples/chinook/tbox.yaml").resolve()),
        "dsn": action_engine.url.render_as_string(hide_password=False),
        "api_key": "worker-key",
    }}}))
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith("ODA_ACTION_AUTH_") and key != "ODA_MCP_RESOURCE_URL"}
    environment["ODA_TENANTS"] = str(tenants_path)
    process = subprocess.Popen(
        [str(Path(sys.executable).parent / "oda"), "mcp", "--transport", "streamable-http",
         "--tenant", "tenant-a", "--host", "127.0.0.1", "--port", str(port)],
        env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail(f"MCP server exited: {process.stderr.read().decode()}")
            try:
                response = httpx.get(f"http://127.0.0.1:{port}/mcp", timeout=0.5)
                break
            except httpx.ConnectError:
                time.sleep(0.1)
        else:
            pytest.fail("MCP server did not start")
        assert response.status_code != 401
    finally:
        process.terminate()
        process.wait(timeout=5)
        process.stderr.close()
