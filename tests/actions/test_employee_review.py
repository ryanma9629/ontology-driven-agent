"""Independent employee approval through the public REST review entry point."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import httpx
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.application.service import OdaService
from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.runtime.action_auth import EnterpriseActionAuth
from oda.runtime.tenants import TenantConfig, TenantRegistry, action_policy
from oda.tbox.loader import load_tbox
from oda.transport.rest.app import create_app


@pytest.fixture
def review_case(action_engine, request):
    if action_engine.dialect.name != "postgresql":
        pytest.skip("Chinook SQL Action inspection requires PostgreSQL")
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE SCHEMA chinook")
        conn.exec_driver_sql("CREATE TABLE chinook.track (track_id INTEGER PRIMARY KEY, unit_price NUMERIC(10,2))")
        conn.exec_driver_sql("INSERT INTO chinook.track VALUES (1, 0.99)")

    identities = {
        "requester-token": ("zhang", "agent-a", "tenant-a"),
        "requester-other-agent-token": ("zhang", "agent-b", "tenant-a"),
        "reviewer-token": ("li", "review-app", "tenant-a"),
    }
    decision = {"allow": True}
    checks = []

    def enterprise(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/introspect":
            identity = identities.get(request.content.decode().removeprefix("token="))
            if identity is None:
                return httpx.Response(200, json={"active": False})
            subject, client_id, tenant_id = identity
            return httpx.Response(200, json={
                "active": True, "iss": "https://identity.test", "aud": "oda-service",
                "exp": 4102444800, "sub": subject, "client_id": client_id, "tenant_id": tenant_id,
            })
        if request.url.path == "/authorize":
            checks.append(request.read().decode())
            if decision.get("unavailable"):
                raise httpx.ConnectError("PDP unavailable")
            return httpx.Response(200, json=decision)
        raise AssertionError("Unexpected enterprise endpoint")

    tenant = TenantConfig(
        tenant_id="tenant-a", tbox_path="examples/chinook/tbox.yaml", dsn="unused", api_key="worker-key",
        require_employee_for_writes=True,
        action_review_api_key="review-key", action_review_principal_id="legacy-reviewer",
        action_client_grants={"agent-a": {
            "Track.set_unit_price": ("preview", "execute", "status"),
            "Track.bump_price": ("preview", "execute", "status"),
        }, "agent-b": {"Track.set_unit_price": ("execute", "status")}},
        action_review_separation_of_duties=("Track.set_unit_price",),
        action_validity_periods=getattr(request, "param", {}),
    )
    service = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), action_engine, tenant="tenant-a",
        require_employee_for_writes=True, action_policy=action_policy(tenant),
    )
    registry = TenantRegistry(employee_auth=EnterpriseActionAuth(
        issuer="https://identity.test", audience="oda-service",
        introspection_url="https://identity.test/introspect",
        permission_url="https://identity.test/authorize",
        client_id="oda", client_secret="secret", permission_token="pdp-secret",
        http_client=httpx.Client(transport=httpx.MockTransport(enterprise)),
    ))
    registry.register_service("worker-key", service)
    registry.register_service("review-key", service, actor=ActionActor("tenant-a", "legacy-reviewer"))
    return TestClient(create_app(registry)), action_engine, identities, decision, checks


@pytest.fixture
def action_clock(monkeypatch):
    class FrozenDatetime(datetime):
        current = datetime(2026, 9, 18, 8, 0, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz) if tz else cls.current.replace(tzinfo=None)

    monkeypatch.setattr("oda.abox.actions.store.datetime", FrozenDatetime)
    monkeypatch.setattr("oda.abox.actions.operations.datetime", FrozenDatetime)
    monkeypatch.setattr("oda.abox.actions.sql.datetime", FrozenDatetime)
    return FrozenDatetime


def _prepare(client):
    result = client.post("/tools/invoke_action", json={
        "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"}, "idempotency_key": "review-price-once",
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert result["ok"] is True
    assert result["data"]["status"] == "prepared"
    invocation_id = result["data"]["invocation_id"]
    pending = client.post("/tools/invoke_action", json={"mode": "execute", "invocation_id": invocation_id},
                          headers={"Authorization": "Bearer requester-token"}).json()
    assert pending["data"]["status"] == "pending_approval"
    return invocation_id


def _price(engine):
    with engine.connect() as conn:
        return conn.exec_driver_sql("SELECT unit_price FROM chinook.track WHERE track_id = 1").scalar_one()


def _review_event(engine, invocation_id, status):
    events = sa.Table("action_invocation_events", sa.MetaData(schema="oda"), autoload_with=engine)
    with engine.connect() as conn:
        return conn.execute(sa.select(events.c.occurred_at, events.c.detail).where(
            events.c.invocation_id == invocation_id, events.c.status == status,
        )).mappings().one()


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 120, "execution_seconds": 3600,
}}], indirect=True)
def test_write_action_uses_configured_approval_period_at_public_preview(review_case):
    client, _, _, _, _ = review_case
    before = datetime.now().astimezone()
    prepared = client.post("/tools/invoke_action", json={
        "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"}, "idempotency_key": "configured-period",
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert prepared["ok"] is True
    deadline = datetime.fromisoformat(prepared["data"]["expires_at"])
    assert before + timedelta(seconds=120) <= deadline <= datetime.now().astimezone() + timedelta(seconds=120)


@pytest.mark.parametrize("review_case", [{
    "Track.set_unit_price": {"approval_seconds": 120},
    "Track.bump_price": {"approval_seconds": 60},
}], indirect=True)
def test_public_previews_use_their_own_action_periods(review_case):
    client, _, _, _, _ = review_case
    started = datetime.now().astimezone()
    first = client.post("/tools/invoke_action", json={
        "mode": "preview", "concept": "Track", "action": "set_unit_price", "key": 1,
        "args": {"unit_price": "1.29"}, "idempotency_key": "set-period",
    }, headers={"Authorization": "Bearer requester-token"}).json()
    second = client.post("/tools/invoke_action", json={
        "mode": "preview", "concept": "Track", "action": "bump_price", "key": 1,
        "args": {"delta": "0.30"}, "idempotency_key": "bump-period",
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert first["ok"] is True and second["ok"] is True
    first_deadline = datetime.fromisoformat(first["data"]["expires_at"])
    second_deadline = datetime.fromisoformat(second["data"]["expires_at"])
    assert started + timedelta(seconds=120) <= first_deadline <= datetime.now().astimezone() + timedelta(seconds=120)
    assert started + timedelta(seconds=60) <= second_deadline <= datetime.now().astimezone() + timedelta(seconds=60)


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 3, "execution_seconds": 30,
}}], indirect=True)
def test_approval_near_deadline_opens_separate_execution_period(review_case, action_clock):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    before = client.post("/tools/invoke_action", json={
        "mode": "status", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()["data"]
    action_clock.current += timedelta(seconds=2, microseconds=999999)
    approved = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert approved["ok"] is True
    assert approved["data"]["status"] == "ready"
    assert datetime.fromisoformat(approved["data"]["expires_at"]) > datetime.fromisoformat(before["expires_at"])
    action_clock.current += timedelta(microseconds=2)
    executed = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert executed["data"]["status"] == "succeeded"
    assert _price(engine) == Decimal("1.29")


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 1, "execution_seconds": 30,
}}], indirect=True)
def test_pending_write_cannot_be_approved_after_configured_deadline(review_case, action_clock):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    action_clock.current += timedelta(seconds=1)
    reviewed = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert reviewed["ok"] is True
    assert reviewed["data"]["status"] == "expired"
    assert _price(engine) == Decimal("0.99")


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 30, "execution_seconds": 1,
}}], indirect=True)
def test_ready_write_cannot_execute_after_configured_deadline(review_case, action_clock):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    approved = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert approved["data"]["status"] == "ready"
    action_clock.current += timedelta(seconds=1)
    expired = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert expired["data"]["status"] == "expired"
    assert _price(engine) == Decimal("0.99")


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 30, "execution_seconds": 3600,
}}], indirect=True)
@pytest.mark.parametrize("change", ["permission_revoked", "business_state_changed"])
def test_extended_execution_period_does_not_preserve_stale_authority_or_state(review_case, change):
    client, engine, _, permission, _ = review_case
    invocation_id = _prepare(client)
    approved = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert approved["data"]["status"] == "ready"
    if change == "permission_revoked":
        permission["allow"] = False
        expected_price = Decimal("0.99")
    else:
        with engine.begin() as conn:
            conn.exec_driver_sql("UPDATE chinook.track SET unit_price = 1.09 WHERE track_id = 1")
        expected_price = Decimal("1.09")
    refused = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()
    if change == "permission_revoked":
        assert refused["ok"] is False
        assert refused["error"]["code"] == "permission_denied"
    else:
        assert refused["data"]["status"] == "failed"
        assert refused["data"]["error"]["code"] == "action_state_changed"
    assert _price(engine) == expected_price


@pytest.mark.parametrize("review_case", [{"Track.set_unit_price": {
    "approval_seconds": 30, "execution_seconds": 60,
}}], indirect=True)
def test_changed_execution_deadline_cannot_extend_an_approved_write(review_case):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    approved = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert approved["data"]["status"] == "ready"
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE oda.action_invocations SET execution_expires_at = execution_expires_at + INTERVAL '1 day' "
            "WHERE invocation_id = %s", (invocation_id,),
        )
    refused = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert refused["ok"] is False
    assert refused["error"]["code"] == "conflict"
    assert _price(engine) == Decimal("0.99")


def test_eligible_reviewer_approves_fixed_change_without_executing(review_case):
    client, engine, _, _, checks = review_case
    invocation_id = _prepare(client)
    path = f"/admin/actions/invocations/{invocation_id}"
    headers = {"Authorization": "Bearer reviewer-token"}

    inspected = client.get(path, headers=headers).json()
    assert inspected["ok"] is True
    assert inspected["data"]["target"] == {"track_id": 1}
    assert inspected["data"]["preview"]["available"] is True
    assert inspected["data"]["args"] == {"unit_price": "1.29"}

    approved = client.post(path + "/decision", json={"decision": "approve"}, headers=headers).json()
    assert approved["ok"] is True
    assert approved["data"]["status"] == "ready"
    assert _price(engine) == Decimal("0.99")
    assert any('"mode":"review"' in check for check in checks)
    reviewed = client.get(path, headers=headers).json()["data"]
    assert reviewed["reviewed_by"] == 'user:["https://identity.test","li"]'
    assert reviewed["reviewed_at"] is not None
    assert reviewed["args"] == {"unit_price": "1.29"}
    audit = _review_event(engine, invocation_id, "ready")
    assert audit["detail"]["event"] == "approve"
    assert audit["detail"]["reviewer"] == reviewed["reviewed_by"]
    assert len(audit["detail"]["approval_fingerprint"]) == 64
    assert audit["occurred_at"].isoformat() == reviewed["reviewed_at"]

    status = client.post("/tools/invoke_action", json={"mode": "status", "invocation_id": invocation_id},
                         headers={"Authorization": "Bearer requester-token"}).json()
    assert status["data"]["approval"]["status"] == "approved"
    assert _price(engine) == Decimal("0.99")

    executed = client.post("/tools/invoke_action", json={"mode": "execute", "invocation_id": invocation_id},
                           headers={"Authorization": "Bearer requester-token"}).json()
    assert executed["data"]["status"] == "succeeded"
    assert _price(engine) == Decimal("1.29")


def test_chinook_price_change_survives_review_and_cross_agent_continuation(review_case):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    approved = client.post(
        f"/admin/actions/invocations/{invocation_id}/decision",
        json={"decision": "approve"}, headers={"Authorization": "Bearer reviewer-token"},
    ).json()
    assert approved["data"]["status"] == "ready"
    assert _price(engine) == Decimal("0.99")

    headers = {"Authorization": "Bearer requester-other-agent-token"}
    executed = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers=headers).json()
    assert executed["data"]["status"] == "succeeded"
    assert executed["data"]["result"] == {"unit_price": "1.29"}
    assert _price(engine) == Decimal("1.29")

    replay = client.post("/tools/invoke_action", json={
        "mode": "execute", "invocation_id": invocation_id,
    }, headers=headers).json()
    assert replay["data"]["status"] == "succeeded"
    assert replay["data"]["result"] == executed["data"]["result"]
    status = client.post("/tools/invoke_action", json={
        "mode": "status", "invocation_id": invocation_id,
    }, headers={"Authorization": "Bearer requester-token"}).json()
    assert status["data"]["status"] == "succeeded"
    assert _price(engine) == Decimal("1.29")


@pytest.mark.parametrize("credential", [None, "forged-token", "review-key", "worker-key", "requester-token"])
def test_untrusted_or_self_reviewer_cannot_approve(review_case, credential):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    headers = {"Authorization": f"Bearer {credential}"} if credential else {}
    decision = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"}, headers=headers).json()
    assert decision["ok"] is False
    assert decision["error"]["code"] == "permission_denied"
    assert _price(engine) == Decimal("0.99")


@pytest.mark.parametrize("change", ["denied", "unavailable", "wrong_tenant"])
def test_ineligible_reviewer_cannot_approve(review_case, change):
    client, engine, identities, decision, _ = review_case
    invocation_id = _prepare(client)
    if change == "denied":
        decision["allow"] = False
    elif change == "unavailable":
        decision["unavailable"] = True
    else:
        identities["reviewer-token"] = ("li", "review-app", "tenant-b")
    response = client.post(f"/admin/actions/invocations/{invocation_id}/decision",
                           json={"decision": "approve"},
                           headers={"Authorization": "Bearer reviewer-token"}).json()
    assert response["ok"] is False
    assert response["error"]["code"] in {"permission_denied", "not_found"}
    assert _price(engine) == Decimal("0.99")


def test_reviewer_denial_is_terminal_and_does_not_write(review_case):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    path = f"/admin/actions/invocations/{invocation_id}"
    headers = {"Authorization": "Bearer reviewer-token"}
    denied = client.post(path + "/decision", json={"decision": "deny"}, headers=headers).json()
    assert denied["ok"] is True
    assert denied["data"]["status"] == "denied"
    assert _price(engine) == Decimal("0.99")
    audit = _review_event(engine, invocation_id, "denied")
    assert audit["detail"]["event"] == "deny"
    assert audit["detail"]["reviewer"] == 'user:["https://identity.test","li"]'
    replay = client.post(path + "/decision", json={"decision": "approve"}, headers=headers).json()
    assert replay["ok"] is False
    status = client.post("/tools/invoke_action", json={"mode": "execute", "invocation_id": invocation_id},
                         headers={"Authorization": "Bearer requester-token"}).json()
    assert status["data"]["status"] == "denied"
    assert _price(engine) == Decimal("0.99")


def test_model_authored_reviewer_fields_are_rejected(review_case):
    client, engine, _, _, _ = review_case
    invocation_id = _prepare(client)
    path = f"/admin/actions/invocations/{invocation_id}/decision"
    for field in ({"reviewer": "li"}, {"approved_by": "li"}):
        response = client.post(path, json={"decision": "approve", **field},
                               headers={"Authorization": "Bearer reviewer-token"}).json()
        assert response["ok"] is False
    assert _price(engine) == Decimal("0.99")


def test_revoked_review_eligibility_at_decision_time_cannot_approve(review_case):
    client, engine, _, decision, _ = review_case
    invocation_id = _prepare(client)
    path = f"/admin/actions/invocations/{invocation_id}"
    headers = {"Authorization": "Bearer reviewer-token"}
    inspected = client.get(path, headers=headers).json()
    assert inspected["ok"] is True
    decision["allow"] = False
    rejected = client.post(path + "/decision", json={"decision": "approve"}, headers=headers).json()
    assert rejected["ok"] is False
    assert rejected["error"]["code"] == "permission_denied"
    assert _price(engine) == Decimal("0.99")


def test_legacy_service_owned_pending_write_cannot_gain_new_approval(review_case):
    client, engine, _, _, _ = review_case
    legacy = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), engine, tenant="tenant-a",
        action_policy=ActionPolicy({"service:tenant-a": {"Track.set_unit_price": {"execute", "status"}}}),
        require_employee_for_writes=False,
    )
    pending = legacy.invoke_action(
        mode="execute", concept="Track", action="set_unit_price", key=1,
        args={"unit_price": "1.29"}, idempotency_key="legacy-pending",
    )
    assert pending["status"] == "pending_approval"

    decision = client.post(
        f"/admin/actions/invocations/{pending['invocation_id']}/decision",
        json={"decision": "approve"}, headers={"Authorization": "Bearer review-key"},
    ).json()
    assert decision["error"]["code"] == "permission_denied"
    assert legacy.invoke_action(mode="status", invocation_id=pending["invocation_id"])["status"] == "pending_approval"
    assert _price(engine) == Decimal("0.99")


def test_legacy_ready_write_cannot_be_claimed_but_terminal_receipt_is_visible_to_admin(review_case):
    client, engine, _, _, _ = review_case
    legacy = OdaService(
        load_tbox("examples/chinook/tbox.yaml"), engine, tenant="tenant-a",
        action_policy=ActionPolicy(
            {"service:tenant-a": {"Track.set_unit_price": {"execute", "status"}}},
            reviewers={"legacy-reviewer"},
        ),
        require_employee_for_writes=False,
    )
    pending = legacy.invoke_action(
        mode="execute", concept="Track", action="set_unit_price", key=1,
        args={"unit_price": "1.29"}, idempotency_key="legacy-ready",
    )
    invocation_id = pending["invocation_id"]
    legacy.decide_action_invocation(invocation_id, "approve", actor=ActionActor("tenant-a", "legacy-reviewer"))

    for token in ("worker-key", "requester-token"):
        denied = client.post("/tools/invoke_action", json={
            "mode": "execute", "invocation_id": invocation_id,
        }, headers={"Authorization": f"Bearer {token}"}).json()
        assert denied["ok"] is False
        assert denied["error"]["code"] in {"permission_denied", "not_found"}
    assert _price(engine) == Decimal("0.99")
    assert legacy.invoke_action(mode="status", invocation_id=invocation_id)["status"] == "ready"

    legacy.invoke_action(mode="execute", invocation_id=invocation_id)
    historical = client.get(
        f"/admin/actions/invocations/{invocation_id}",
        headers={"Authorization": "Bearer review-key"},
    ).json()
    assert historical["ok"] is True
    assert historical["data"]["status"] == "succeeded"
    assert historical["data"]["requester"] == "service:tenant-a"
    assert historical["data"]["result"] == {"unit_price": "1.29"}
