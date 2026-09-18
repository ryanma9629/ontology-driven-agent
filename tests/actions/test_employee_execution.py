"""Protected employee execution through the public REST Action lifecycle."""

from __future__ import annotations

from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient

from oda.abox.actions.policy import ActionPolicy
from oda.application.service import OdaService
from oda.runtime.action_auth import EnterpriseActionAuth
from oda.runtime.tenants import TenantConfig, TenantRegistry, action_policy
from oda.tbox.loader import load_tbox
from oda.transport.rest.app import create_app


@pytest.fixture
def employee_price_app(action_engine):
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Chinook SQL Action execution requires PostgreSQL")
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA chinook")
        conn.exec_driver_sql("CREATE TABLE chinook.track (track_id INTEGER PRIMARY KEY, unit_price NUMERIC(10,2))")
        conn.exec_driver_sql("INSERT INTO chinook.track VALUES (1, 0.99), (2, 2.99)")
    claims = {
        "active": True, "iss": "https://identity.test", "aud": "oda-service",
        "exp": 4102444800, "sub": "zhang", "client_id": "agent-a", "tenant_id": "tenant-a",
    }
    decision = {"allow": True}
    enterprise_calls: list[tuple[str, str | None]] = []

    def enterprise(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/introspect":
            enterprise_calls.append(("introspect", None))
            if request.content != b"token=employee-token":
                return httpx.Response(200, json={"active": False})
            return httpx.Response(200, json=claims)
        if request.url.path == "/authorize":
            enterprise_calls.append(("authorize", request.url.path))
            if decision.get("unavailable"):
                raise httpx.ConnectError("Enterprise authorization unavailable")
            return httpx.Response(200, json=decision)
        raise AssertionError("Unexpected enterprise endpoint")

    tenant = TenantConfig(
        tenant_id="tenant-a", tbox_path="examples/chinook/tbox.yaml", dsn="unused", api_key="worker-key",
        require_employee_for_writes=True,
        action_client_grants={"agent-a": {
            "Track.set_unit_price": ("preview", "execute", "status"),
            "Track.bump_price": ("preview", "execute", "status"),
        }},
        preauthorized_actions=("Track.set_unit_price", "Track.bump_price"),
    )
    service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), action_engine, tenant="tenant-a",
        require_employee_for_writes=True,
        action_policy=action_policy(tenant),
    )
    registry = TenantRegistry(employee_auth=EnterpriseActionAuth(
        issuer="https://identity.test", audience="oda-service",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    ))
    registry.register_service("worker-key", service)
    return TestClient(create_app(registry)), action_engine, claims, decision, enterprise_calls


def _invoke(client: TestClient, payload: dict, token: str = "employee-token") -> dict:
    return client.post("/tools/invoke_action", json=payload,
                       headers={"Authorization": f"Bearer {token}"}).json()


def _price(engine, track_id: int = 1) -> Decimal:
    with engine.connect() as conn:
        return conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = %s", (track_id,)).scalar_one()


def _prepare(client: TestClient, *, key: int = 1, price: str = "1.29", idempotency_key: str = "employee-price-once") -> dict:
    return _invoke(client, {
        "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": key,
        "args": {"unit_price": price}, "idempotency_key": idempotency_key,
    })


def test_employee_executes_prepared_price_change_once_after_fresh_authorization(employee_price_app) -> None:
    client, engine, _, _, enterprise_calls = employee_price_app
    prepared = _prepare(client)
    assert prepared["ok"] is True
    assert prepared["data"]["status"] == "prepared"
    assert _price(engine) == Decimal("0.99")

    invocation_id = prepared["data"]["invocation_id"]
    executed = _invoke(client, {"mode": "execute", "invocation_id": invocation_id})
    assert executed["ok"] is True
    assert executed["data"]["status"] == "succeeded"
    assert executed["data"]["effect_state"] == "applied"
    assert executed["data"]["result"]["unit_price"] == "1.29"
    assert _price(engine) == Decimal("1.29")
    assert len(enterprise_calls) == 4

    replay = _invoke(client, {"mode": "execute", "invocation_id": invocation_id})
    assert replay["ok"] is True
    assert replay["data"]["status"] == "succeeded"
    assert replay["data"]["invocation_id"] == invocation_id
    assert _price(engine) == Decimal("1.29")
    status = _invoke(client, {"mode": "status", "invocation_id": invocation_id})
    assert status["data"]["status"] == "succeeded"
    assert status["data"]["result"]["unit_price"] == "1.29"


def test_non_idempotent_chinook_price_bump_is_applied_once(employee_price_app) -> None:
    client, engine, _, _, _ = employee_price_app
    prepared = _invoke(client, {
        "mode": "preview", "concept": "Track", "action": "bump_price", "key": 1,
        "args": {"delta": "0.30"}, "idempotency_key": "bump-once",
    })
    assert prepared["ok"] is True
    invocation_id = prepared["data"]["invocation_id"]
    for _ in range(2):
        result = _invoke(client, {"mode": "execute", "invocation_id": invocation_id})
        assert result["ok"] is True
        assert result["data"]["status"] == "succeeded"
    assert _price(engine) == Decimal("1.29")


def test_revoked_employee_permission_denies_execution_without_changing_price(employee_price_app) -> None:
    client, engine, _, decision, _ = employee_price_app
    prepared = _prepare(client)
    invocation_id = prepared["data"]["invocation_id"]
    decision["allow"] = False

    denied = _invoke(client, {"mode": "execute", "invocation_id": invocation_id})
    assert denied["ok"] is False
    assert denied["error"]["code"] == "permission_denied"
    assert _price(engine) == Decimal("0.99")

    decision["allow"] = True
    status = _invoke(client, {"mode": "status", "invocation_id": invocation_id})
    assert status["ok"] is True
    assert status["data"]["status"] == "prepared"


@pytest.mark.parametrize("change", ["missing", "forged", "expired", "other_employee", "other_agent", "pdp_unavailable"])
def test_changed_or_unavailable_execution_identity_cannot_write(employee_price_app, change: str) -> None:
    client, engine, claims, decision, _ = employee_price_app
    prepared = _prepare(client)
    invocation_id = prepared["data"]["invocation_id"]
    if change == "expired":
        claims["exp"] = 1
    elif change == "other_employee":
        claims["sub"] = "li"
    elif change == "other_agent":
        claims["client_id"] = "agent-b"
    elif change == "pdp_unavailable":
        decision["unavailable"] = True

    if change == "missing":
        denied = client.post("/tools/invoke_action", json={"mode": "execute", "invocation_id": invocation_id}).json()
    else:
        token = "forged-token" if change == "forged" else "employee-token"
        denied = _invoke(client, {"mode": "execute", "invocation_id": invocation_id}, token=token)
    assert denied["ok"] is False
    assert denied["error"]["code"] in {"permission_denied", "not_found"}
    assert _price(engine) == Decimal("0.99")


def test_removed_agent_execute_grant_denies_prepared_write(employee_price_app) -> None:
    client, engine, claims, decision, _ = employee_price_app
    invocation_id = _prepare(client)["data"]["invocation_id"]

    def enterprise(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=claims if request.url.path == "/introspect" else decision)

    auth = EnterpriseActionAuth(
        issuer="https://identity.test", audience="oda-service",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    )
    restricted_service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), engine, tenant="tenant-a",
        require_employee_for_writes=True,
        action_policy=ActionPolicy(
            client_grants={"agent-a": {"Track.set_unit_price": {"preview", "status"}}},
            employee_preauthorized={"Track.set_unit_price"},
        ),
    )
    registry = TenantRegistry(employee_auth=auth)
    registry.register_service("worker-key", restricted_service)
    restricted_client = TestClient(create_app(registry))

    denied = _invoke(restricted_client, {"mode": "execute", "invocation_id": invocation_id})
    assert denied["ok"] is False
    assert denied["error"]["code"] == "permission_denied"
    assert _price(engine) == Decimal("0.99")


def test_execution_cannot_change_target_arguments_or_spoof_identity(employee_price_app) -> None:
    client, engine, _, _, _ = employee_price_app
    invocation_id = _prepare(client)["data"]["invocation_id"]
    for extra in ({"key": 2}, {"args": {"unit_price": "9.99"}}, {"principal_id": "admin"}):
        denied = _invoke(client, {"mode": "execute", "invocation_id": invocation_id, **extra})
        assert denied["ok"] is False
        assert denied["error"]["code"] == "validation_error"
    assert _price(engine) == Decimal("0.99")
    assert _price(engine, 2) == Decimal("2.99")


def test_idempotency_key_cannot_be_reused_for_another_price_intent(employee_price_app) -> None:
    client, engine, _, _, _ = employee_price_app
    first = _prepare(client)
    assert first["ok"] is True
    executed = _invoke(client, {"mode": "execute", "invocation_id": first["data"]["invocation_id"]})
    assert executed["data"]["status"] == "succeeded"
    conflict = _prepare(client, key=2, price="9.99")
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "conflict"
    assert _price(engine) == Decimal("1.29")
    assert _price(engine, 2) == Decimal("2.99")


def test_changed_business_state_rejects_prepared_execution(employee_price_app) -> None:
    client, engine, _, _, _ = employee_price_app
    invocation_id = _prepare(client)["data"]["invocation_id"]
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE chinook.track SET unit_price = 1.09 WHERE track_id = 1")
    refused = _invoke(client, {"mode": "execute", "invocation_id": invocation_id})
    assert refused["ok"] is True
    assert refused["data"]["status"] == "failed"
    assert refused["data"]["effect_state"] == "not_applied"
    assert refused["data"]["error"]["code"] == "action_state_changed"
    assert _price(engine) == Decimal("1.09")


def test_service_key_and_new_direct_execute_cannot_bypass_employee_preview(employee_price_app) -> None:
    client, engine, _, _, _ = employee_price_app
    invocation_id = _prepare(client)["data"]["invocation_id"]
    legacy = _invoke(client, {"mode": "execute", "invocation_id": invocation_id}, token="worker-key")
    assert legacy["ok"] is False
    direct = _invoke(client, {
        "mode": "execute", "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"}, "idempotency_key": "another-intent",
    })
    assert direct["ok"] is False
    assert _price(engine) == Decimal("0.99")
