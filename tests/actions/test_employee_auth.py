"""Employee-owned write preparation through the public REST entry point."""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.abox.actions.store import migrate_action_metadata
from oda.application.service import OdaService
from oda.runtime.action_auth import EnterpriseActionAuth
from oda.runtime.config import ActionsConfig, OdaConfig
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox, parse_tbox
from oda.transport.rest.app import create_app


@pytest.fixture
def protected_rest(tmp_path):
    engine = sa.create_engine(f"sqlite+pysqlite:///{tmp_path / 'actions.sqlite'}")
    migrate_action_metadata(engine)
    tbox = parse_tbox({"version": 2, "object_types": {"Track": {
        "description": "An audio track.", "source": "tracks",
        "key": {"parts": ["track_id"]}, "title": "track_id",
        "properties": {"track_id": {"type": "int", "description": "Identity."}},
        "actions": {
            "notify": {
                "description": "Send a track update.", "effect": "http",
                "http": {"url": "https://business.test/notify", "method": "POST", "write": True},
            },
            "inspect": {
                "description": "Inspect a track.", "effect": "http",
                "http": {"url": "https://business.test/inspect", "method": "GET", "write": False},
            },
        },
    }}})
    service = OdaService(
        tbox, engine, tenant="tenant-a", require_employee_for_writes=True,
        action_policy=ActionPolicy(
            grants={"service:tenant-a": {"Track.inspect": {"preview"}}},
            client_grants={"agent-a": {"Track.notify": {"preview"}}}, reviewers={"reviewer"},
        ),
    )
    requests: list[str] = []
    claims = {
        "active": True, "iss": "https://identity.test", "aud": "https://oda.test",
        "exp": 4102444800, "sub": "zhang", "client_id": "agent-a", "tenant_id": "tenant-a",
    }
    decision = {"allow": True}

    def enterprise(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path == "/introspect":
            if request.content != b"token=employee-token":
                return httpx.Response(200, json={"active": False})
            return httpx.Response(200, json=claims)
        if request.url.path == "/authorize":
            return httpx.Response(200, json=decision)
        raise AssertionError("business Action must not be dispatched during preview")

    auth = EnterpriseActionAuth(
        issuer="https://identity.test", audience="https://oda.test",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    )
    registry = TenantRegistry(employee_auth=auth)
    registry.register_service("worker-key", service)
    registry.register_service("reviewer-key", service, actor=ActionActor("tenant-a", "reviewer"))
    client = TestClient(create_app(registry))
    yield client, requests, claims, decision, service
    engine.dispose()


def _preview(client: TestClient, token: str = "employee-token", **changes):
    body = {
        "mode": "preview", "concept": "Track", "action": "notify", "key": 1,
        "idempotency_key": "zhang-notify-once",
    }
    body.update(changes)
    return client.post("/tools/invoke_action", json=body, headers={"Authorization": f"Bearer {token}"})


def _assert_no_invocations(client: TestClient) -> None:
    review = client.get("/admin/actions/invocations", headers={"Authorization": "Bearer reviewer-key"}).json()
    assert review["ok"] is True
    assert review["data"] == []


def test_employee_can_prepare_a_protected_write_without_dispatch(protected_rest) -> None:
    client, requests, _, _, _ = protected_rest

    response = _preview(client)

    assert response.json()["ok"] is True
    assert response.json()["data"]["status"] == "prepared"
    assert requests == ["/introspect", "/authorize"]
    review = client.get(
        f"/admin/actions/invocations/{response.json()['data']['invocation_id']}",
        headers={"Authorization": "Bearer reviewer-key"},
    ).json()
    assert review["ok"] is True
    assert "zhang" in review["data"]["requester"]
    assert review["data"]["calling_principal"] == "agent-a"
    assert "employee-token" not in str(review)


@pytest.mark.parametrize("token", [None, "forged-token"])
def test_missing_or_forged_employee_token_cannot_prepare(protected_rest, token) -> None:
    client, _, _, _, _ = protected_rest
    if token is None:
        response = client.post("/tools/invoke_action", json={
            "mode": "preview", "concept": "Track", "action": "notify", "key": 1,
        })
    else:
        response = _preview(client, token)
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "permission_denied"
    _assert_no_invocations(client)


@pytest.mark.parametrize("bad_claim", [
    {"active": False}, {"exp": 1}, {"iss": "https://other.test"},
    {"aud": "https://other.test"}, {"tenant_id": "other-tenant"},
    {"client_id": "other-agent"}, {"sub": ""},
])
def test_invalid_or_ungranted_employee_claims_cannot_prepare(protected_rest, bad_claim) -> None:
    client, _, claims, _, _ = protected_rest
    claims.update(bad_claim)
    response = _preview(client)
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "permission_denied"
    _assert_no_invocations(client)


def test_pdp_denial_cannot_prepare(protected_rest) -> None:
    client, _, _, decision, _ = protected_rest
    decision["allow"] = False
    response = _preview(client)
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "permission_denied"
    _assert_no_invocations(client)


def test_pdp_unavailable_cannot_prepare(protected_rest) -> None:
    client, _, _, decision, _ = protected_rest
    decision.clear()
    response = _preview(client)
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "permission_denied"
    _assert_no_invocations(client)


def test_service_key_cannot_prepare_protected_write(protected_rest) -> None:
    client, requests, _, _, _ = protected_rest
    response = _preview(client, "worker-key")
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "permission_denied"
    assert requests == []
    _assert_no_invocations(client)


def test_service_key_can_still_preview_a_granted_read_action(protected_rest) -> None:
    client, requests, _, _, _ = protected_rest
    response = _preview(client, "worker-key", action="inspect", idempotency_key="inspect-once")
    assert response.json()["ok"] is True
    assert requests == []


def test_deployment_service_without_enterprise_auth_denies_write_but_keeps_service_reads(action_engine) -> None:
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Configured Action service requires PostgreSQL")
    service = OdaService.from_config(
        "examples/chinook/tbox.yaml", str(action_engine.url), tenant="tenant-a",
        config=OdaConfig(actions=ActionsConfig(grants={"Track.set_unit_price": ["preview", "execute", "status"]})),
    )
    registry = TenantRegistry()
    registry.register_service("worker-key", service)
    client = TestClient(create_app(registry))
    try:
        write = {
            "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
            "args": {"unit_price": "1.29"}, "idempotency_key": "missing-enterprise-auth",
        }
        denied = client.post("/tools/invoke_action", json=write,
                             headers={"Authorization": "Bearer worker-key"}).json()
        assert denied["error"]["code"] == "permission_denied"
        from oda.transport.mcp import create_mcp
        local = asyncio.run(create_mcp(service).call_tool("invoke_action", write))
        local_result = local[1] if isinstance(local, tuple) else json.loads(local[0].text)
        assert local_result["error"]["code"] == "permission_denied"
        readable = client.post("/tools/list_ontology_entities", json={},
                               headers={"Authorization": "Bearer worker-key"}).json()
        assert readable["ok"] is True
    finally:
        service._engine.dispose()


def test_employee_cannot_skip_preview_or_supply_identity(protected_rest) -> None:
    client, requests, _, _, _ = protected_rest
    direct = _preview(client, mode="execute")
    assert direct.json()["ok"] is False
    spoofed = _preview(client, principal_id="boss")
    assert spoofed.json()["ok"] is False
    assert requests == ["/introspect"]


def test_protected_mcp_write_fails_closed(protected_rest) -> None:
    _, _, _, _, service = protected_rest
    from oda.transport.mcp import create_mcp
    result = asyncio.run(create_mcp(service).call_tool("invoke_action", {
        "mode": "preview", "concept": "Track", "action": "notify", "key": 1,
    }))
    body = result[1] if isinstance(result, tuple) else json.loads(result[0].text)
    assert body["ok"] is False
    assert body["error"]["code"] == "permission_denied"


def test_employee_previews_sql_price_write_without_changing_business_row(action_engine) -> None:
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Chinook SQL Action preview requires PostgreSQL")
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA chinook")
        conn.exec_driver_sql("CREATE TABLE chinook.track (track_id INTEGER PRIMARY KEY, unit_price NUMERIC(10,2))")
        conn.exec_driver_sql("INSERT INTO chinook.track VALUES (1, 0.99)")
    policy = ActionPolicy(
        client_grants={"agent-a": {"Track.set_unit_price": {"preview"}}}, reviewers={"reviewer"},
    )
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), action_engine, tenant="tenant-a", action_policy=policy,
                         require_employee_for_writes=True)

    def enterprise(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/introspect":
            return httpx.Response(200, json={
                "active": True, "iss": "https://identity.test", "aud": "oda-service",
                "exp": 4102444800, "sub": "zhang", "client_id": "agent-a", "tenant_id": "tenant-a",
            })
        return httpx.Response(200, json={"allow": True})

    registry = TenantRegistry(employee_auth=EnterpriseActionAuth(
        issuer="https://identity.test", audience="oda-service",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    ))
    registry.register_service("worker-key", service)
    registry.register_service("reviewer-key", service, actor=ActionActor("tenant-a", "reviewer"))
    client = TestClient(create_app(registry))
    response = client.post("/tools/invoke_action", json={
        "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"}, "idempotency_key": "employee-price-once",
    }, headers={"Authorization": "Bearer employee-token"}).json()
    assert response["ok"] is True
    assert response["data"]["status"] == "prepared"
    assert response["data"]["preview"]["available"] is True
    with action_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one() == Decimal("0.99")
    review = client.get(f"/admin/actions/invocations/{response['data']['invocation_id']}",
                        headers={"Authorization": "Bearer reviewer-key"}).json()
    assert review["data"]["calling_principal"] == "agent-a"
