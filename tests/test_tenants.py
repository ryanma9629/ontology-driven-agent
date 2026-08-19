"""Tests for multi-tenancy: per-tenant services + API-key auth (SPEC §12)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from ontoda.api.app import create_app
from ontoda.service import OntodaService
from ontoda.tenants import TenantRegistry
from ontoda.tbox.loader import load_tbox

TEST_DSN_URL = "postgresql+psycopg://postgres:ontoda@127.0.0.1:55433/chinook"


def _tenant_service(tenant_id: str, engine, **kwargs) -> OntodaService:
    return OntodaService(load_tbox("examples/chinook.yaml"), engine, tenant=tenant_id, **kwargs)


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
    body = _post(client, "/tools/query_ontology", {"query": {"select": "Invoice", "limit": 1}}, "key-acme").json()
    assert body["ok"] is True
    assert body["data"]["items"][0]["invoice_id"] is not None


def test_missing_api_key_is_permission_denied(client) -> None:
    body = client.post("/tools/query_ontology", json={"query": {"select": "Invoice"}}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "permission_denied"


def test_unknown_api_key_is_permission_denied(client) -> None:
    body = _post(client, "/tools/query_ontology", {"query": {"select": "Invoice"}}, "key-nope").json()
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
        "    source: track\n"
        "    key: track_id\n"
        "    properties:\n"
        "      name: { type: string }\n",
        encoding="utf-8",
    )
    registry = TenantRegistry()
    registry.register_service("key-acme", _tenant_service("acme", engine))
    registry.register_service(
        "key-mini", OntodaService(load_tbox(str(mini_yaml)), engine, tenant="mini")
    )
    client = TestClient(create_app(registry))

    acme = _post(client, "/tools/query_ontology", {"query": {"select": "Invoice"}}, "key-acme").json()
    assert acme["ok"] is True

    mini_invoice = _post(
        client, "/tools/query_ontology", {"query": {"select": "Invoice"}}, "key-mini"
    ).json()
    assert mini_invoice["ok"] is False
    assert mini_invoice["error"]["code"] == "unknown_concept"

    mini_ok = _post(
        client, "/tools/query_ontology", {"query": {"select": "Gadget", "limit": 1}}, "key-mini"
    ).json()
    assert mini_ok["ok"] is True


def test_tenant_audit_rows_carry_tenant_id(engine) -> None:
    registry = TenantRegistry()
    registry.register_service(
        "key-bob",
        OntodaService(load_tbox("examples/chinook.yaml"), engine, tenant="bob"),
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
            sa.text("SELECT DISTINCT tenant FROM ontoda.action_audit WHERE concept = 'Customer'")
        ).scalars().all()
    assert "bob" in tenants
