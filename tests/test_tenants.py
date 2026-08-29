"""Tests for multi-tenancy: per-tenant services + API-key auth (SPEC §12)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.transport.rest.app import create_app
from oda.application.service import OdaService
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox

TEST_DSN_URL = "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"


def _tenant_service(tenant_id: str, engine, **kwargs) -> OdaService:
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, tenant=tenant_id, **kwargs)


@pytest.fixture(scope="module")
def app(engine):
    registry = TenantRegistry()
    registry.register_service("key-acme", _tenant_service("acme", engine))
    registry.register_service("key-bob", _tenant_service("bob", engine))
    return create_app(registry)


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


def _post(client, url, payload, key):
    return client.post(url, json=payload, headers={"Authorization": f"Bearer {key}"})


def test_each_api_key_resolves_its_own_tenant(client) -> None:
    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        "key-acme",
    ).json()
    assert body["ok"] is True
    assert body["data"]["items"][0]["invoice_id"] is not None


def test_missing_api_key_is_permission_denied(client) -> None:
    body = client.post(
        "/tools/query_abox",
        json={"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "permission_denied"


def test_unknown_api_key_is_permission_denied(client) -> None:
    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        "key-nope",
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "permission_denied"


def test_tenants_have_isolated_services(tmp_path, engine) -> None:
    # tenant 'acme' sees the chinook ontology; tenant 'mini' has its own
    mini_yaml = tmp_path / "mini.yaml"
    mini_yaml.write_text(
        "version: 1\n"
        "object_types:\n"
        "  Gadget:\n"
        "    description: a thing\n"
            "    source: chinook.track\n"
        "    key: track_id\n"
        "    properties:\n"
        "      name: { type: string, description: gadget name }\n",
        encoding="utf-8",
    )
    registry = TenantRegistry()
    registry.register_service("key-acme", _tenant_service("acme", engine))
    registry.register_service(
        "key-mini", OdaService(load_tbox(str(mini_yaml)), engine, tenant="mini")
    )
    client = TestClient(create_app(registry))

    acme = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        "key-acme",
    ).json()
    assert acme["ok"] is True

    mini_invoice = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        "key-mini",
    ).json()
    assert mini_invoice["ok"] is False
    assert mini_invoice["error"]["code"] == "validation_error"

    mini_ok = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT g.name AS name FROM Gadget AS g LIMIT 1", "parameters": {}},
        "key-mini",
    ).json()
    assert mini_ok["ok"] is True


def test_tenant_audit_rows_carry_tenant_id(engine) -> None:
    registry = TenantRegistry()
    registry.register_service(
        "key-bob",
        OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, tenant="bob"),
    )
    client = TestClient(create_app(registry))
    _post(
        client,
        "/tools/invoke_action",
        {"concept": "Customer", "action": "lookup_invoices", "key": 1},
        "key-bob",
    )
    with engine.connect() as conn:
        tenants = conn.execute(
            sa.text("SELECT DISTINCT tenant FROM oda.action_audit WHERE concept = 'Customer'")
        ).scalars().all()
    assert "bob" in tenants


def test_load_tenants_parses_http_secrets(tmp_path) -> None:
    from oda.runtime.tenants import load_tenants

    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n"
        "  acme:\n"
        "    tbox: x.yaml\n"
        "    dsn: postgresql://u@h/d\n"
        "    api_key: secret\n"
        "    http_secrets:\n"
        "      Authorization: Bearer abc123\n"
    )
    tenants = load_tenants(str(path))
    assert tenants["acme"].http_secrets == {"Authorization": "Bearer abc123"}
    assert tenants["acme"].api_key == "secret"


def test_http_auth_secret_comes_from_tenant(tmp_path, engine) -> None:
    import httpx

    yaml_file = tmp_path / "auth_tbox.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  X:\n"
        "    description: x\n"
        "    source: chinook.track\n"
        "    key: track_id\n"
        "    actions:\n"
        "      ping:\n"
        "        description: ping\n"
        "        effect: http\n"
        "        http:\n"
        "          method: GET\n"
        "          url: https://example.com/ping\n"
        "          auth: { header: Authorization, from: tenant }\n"
    )
    from oda.tbox.loader import load_tbox

    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json={"ok": True})

    service = OdaService(
        load_tbox(str(yaml_file)),
        engine,
        allow_write_actions=True,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
        http_secrets={"Authorization": "Bearer tenant-token"},
    )
    assert service.invoke_action("X", "ping", key=1)["status"] == 200
    assert seen["auth"] == "Bearer tenant-token"
