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


def test_tenant_action_identity_is_derived_from_service(engine) -> None:
    registry = TenantRegistry()
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, tenant="bob")
    registry.register_service("key-bob", service)
    resolved, actor = registry.resolve_identity("key-bob")
    assert resolved is service
    assert actor.tenant_id == "bob"
    assert actor.principal_id == "service:bob"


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


def test_load_tenants_accepts_distinct_action_validity_periods(tmp_path) -> None:
    from oda.runtime.tenants import action_policy, load_tenants

    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n"
        "  acme:\n"
        "    tbox: x.yaml\n"
        "    dsn: postgresql://u@h/d\n"
        "    api_key: secret\n"
        "    action_validity_periods:\n"
        "      Track.set_unit_price: {approval_seconds: 120, execution_seconds: 30}\n"
        "      Track.bump_price: {approval_seconds: 60, execution_seconds: 10}\n"
    )
    policy = action_policy(load_tenants(str(path))["acme"])
    assert policy.approval_seconds("Track.set_unit_price") == 120
    assert policy.execution_seconds("Track.set_unit_price") == 30
    assert policy.approval_seconds("Track.bump_price") == 60
    assert policy.execution_seconds("Track.bump_price") == 10
    assert policy.approval_seconds("Track.unknown") == 900
    assert policy.execution_seconds("Track.unknown") is None


@pytest.mark.parametrize("period", [0, -1, True, "60"])
def test_load_tenants_rejects_invalid_action_validity_period(tmp_path, period) -> None:
    from oda.runtime.tenants import load_tenants
    import yaml

    path = tmp_path / "tenants.yaml"
    path.write_text(yaml.safe_dump({"tenants": {"acme": {
        "tbox": "x.yaml", "dsn": "postgresql://u@h/d", "api_key": "secret",
        "action_validity_periods": {"Track.set_unit_price": {"approval_seconds": period}},
    }}}))
    with pytest.raises(ValueError, match="positive integer"):
        load_tenants(str(path))


def test_load_tenants_parses_action_review_separation_of_duties(tmp_path) -> None:
    from oda.runtime.tenants import load_tenants

    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n"
        "  acme:\n"
        "    tbox: x.yaml\n"
        "    dsn: postgresql://u@h/d\n"
        "    api_key: service-key\n"
        "    action_review_separation_of_duties: [Track.set_unit_price]\n"
    )
    assert load_tenants(str(path))["acme"].action_review_separation_of_duties == ("Track.set_unit_price",)

    path.write_text(path.read_text().replace("[Track.set_unit_price]", "reviewer"))
    with pytest.raises(ValueError, match="action_review_separation_of_duties must be a list"):
        load_tenants(str(path))


def test_load_tenants_derives_a_non_human_action_identity_and_explicit_mode_grants(tmp_path) -> None:
    from oda.runtime.tenants import action_actor, action_policy, load_tenants

    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n"
        "  acme:\n"
        "    tbox: x.yaml\n"
        "    dsn: postgresql://u@h/d\n"
        "    api_key: secret\n"
        "    action_principal_id: invoice-agent\n"
        "    action_grants:\n"
        "      Track.set_unit_price: [preview, execute]\n"
        "    preauthorized_actions: [Track.set_unit_price]\n"
        "    action_reconcilers: [worker-operator]\n"
    )

    config = load_tenants(str(path))["acme"]
    assert action_actor(config).tenant_id == "acme"
    assert action_actor(config).principal_id == "invoice-agent"
    assert config.action_grants == {"Track.set_unit_price": ("preview", "execute")}
    assert action_policy(config).is_preauthorized(
        action_actor(config), "Track.set_unit_price"
    )
    assert config.action_reconcilers == ("worker-operator",)
    assert action_policy(config).require_reconcile(
        type(action_actor(config))("acme", "worker-operator"), "HTTP Action invocations"
    ) is None


def test_registry_wires_distinct_reviewer_identity_to_same_service(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from oda.runtime.tenants import load_tenants
    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n  acme:\n    tbox: x.yaml\n    dsn: postgresql://u@h/d\n"
        "    api_key: worker-key\n    action_review_api_key: review-key\n"
        "    action_grants:\n      Track.rename: [preview, execute, status]\n"
    )
    calls = []
    def factory(*args, **kwargs):
        calls.append(kwargs)
        return SimpleNamespace(action_identity=kwargs["action_actor"])
    monkeypatch.setattr(OdaService, "from_config", factory)
    registry = TenantRegistry.from_tenants_file(str(path))
    reviewer_service, reviewer = registry.resolve_identity("review-key")
    worker_service, worker = registry.resolve_identity("worker-key")
    assert reviewer_service is worker_service and len(calls) == 1
    assert worker.principal_id == "service:acme"
    assert reviewer.principal_id == "reviewer:acme"
    calls[0]["action_policy"].require_review(reviewer, "Track.rename")
    with pytest.raises(Exception, match="not allowed"):
        calls[0]["action_policy"].require_review(worker, "Track.rename")
    assert load_tenants(str(path))["acme"].action_review_api_key == "review-key"


def test_protected_tenant_requires_enterprise_auth_settings(tmp_path, monkeypatch) -> None:
    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n  acme:\n    tbox: x.yaml\n    dsn: postgresql://u@h/d\n"
        "    api_key: worker-key\n"
        "    action_client_grants:\n      agent-a:\n        Track.notify: [preview]\n"
    )
    for name in ("ISSUER", "AUDIENCE", "INTROSPECTION_URL", "PERMISSION_URL",
                 "CLIENT_ID", "CLIENT_SECRET", "PERMISSION_TOKEN"):
        monkeypatch.delenv(f"ODA_ACTION_AUTH_{name}", raising=False)
    with pytest.raises(ValueError, match="enterprise authentication settings"):
        TenantRegistry.from_tenants_file(str(path))


def test_tenant_write_protection_defaults_on_and_cannot_be_disabled(tmp_path) -> None:
    from oda.runtime.tenants import load_tenants

    path = tmp_path / "tenants.yaml"
    path.write_text(
        "tenants:\n  acme:\n    tbox: x.yaml\n    dsn: postgresql://u@h/d\n"
        "    api_key: worker-key\n    action_grants:\n      Track.set_unit_price: [preview, execute]\n"
    )
    assert load_tenants(str(path))["acme"].require_employee_for_writes is True

    path.write_text(path.read_text() + "    require_employee_for_writes: false\n")
    with pytest.raises(ValueError, match="cannot disable employee protection"):
        load_tenants(str(path))


def test_service_api_key_cannot_be_registered_as_an_employee_actor() -> None:
    from types import SimpleNamespace
    from oda.abox.actions.contracts import ActionActor

    registry = TenantRegistry()
    service = SimpleNamespace(action_identity=ActionActor("tenant-a", "service:tenant-a"))
    spoofed = ActionActor(
        "tenant-a", "user:zhang", calling_principal_id="agent-a",
        authorized_action="Track.set_unit_price", authorized_mode="execute",
    )
    with pytest.raises(ValueError, match="cannot establish employee identity"):
        registry.register_service("spoof-key", service, actor=spoofed)


def test_service_api_key_cannot_inherit_forged_employee_identity_from_service() -> None:
    from types import SimpleNamespace
    from oda.abox.actions.contracts import ActionActor

    spoofed = ActionActor(
        "tenant-a", "user:zhang", calling_principal_id="agent-a",
        authorized_action="Track.set_unit_price", authorized_mode="execute",
    )
    service = SimpleNamespace(action_identity=spoofed)
    registry = TenantRegistry()
    with pytest.raises(ValueError, match="cannot establish employee identity"):
        registry.register_service("worker-key", service)

    registry.register_factory("worker-key", lambda: service, tenant_id="tenant-a")
    with pytest.raises(ValueError, match="cannot establish employee identity"):
        registry.resolve_identity("worker-key")
