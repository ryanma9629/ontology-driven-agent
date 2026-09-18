"""The public Action service lifecycle, with real provider and durable state."""

from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
import sqlalchemy as sa

from oda.application.service import OdaService
from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.errors import OdaError


@pytest.fixture
def action_service(sql_case):
    case = sql_case
    return OdaService(case.tbox, case.engine, tenant=case.actor.tenant_id,
                      action_actor=case.actor, action_policy=case.policy,
                      require_employee_for_writes=False)


def request(mode="execute", **overrides):
    return {"mode": mode, "concept": "Track", "action": "increment_price", "key": 1,
            "args": {"amount": "0.30"}, "idempotency_key": "lifecycle-once", **overrides}


def test_preview_to_execute_replays_exactly_once(action_service, sql_case):
    preview = action_service.invoke_action(**request("preview"))
    assert preview["status"] == "prepared"
    assert sql_case.price() == Decimal("0.99")
    executed = action_service.invoke_action(mode="execute", invocation_id=preview["invocation_id"])
    assert executed["status"] == "succeeded"
    assert executed["result"] == {"unit_price": "1.29"}
    assert action_service.invoke_action(**request())["invocation_id"] == preview["invocation_id"]
    assert sql_case.price() == Decimal("1.29")


def test_new_execute_is_one_call_and_status_is_read_only(action_service, sql_case):
    executed = action_service.invoke_action(**request())
    assert executed["status"] == "succeeded"
    statements = []

    def observe(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    sa.event.listen(sql_case.engine, "before_cursor_execute", observe)
    try:
        status = action_service.invoke_action(mode="status", invocation_id=executed["invocation_id"])
    finally:
        sa.event.remove(sql_case.engine, "before_cursor_execute", observe)
    assert status["result"] == executed["result"]
    assert all(not text.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER")) for text in statements)
    assert all("FROM tracks" not in text for text in statements)


def test_approval_does_not_execute_until_explicit_continuation(sql_case):
    case = sql_case
    policy = ActionPolicy({case.actor.principal_id: {"Track.increment_price": {"preview", "execute", "status"}}},
                          reviewers={"reviewer"})
    service = OdaService(case.tbox, case.engine, tenant=case.actor.tenant_id, action_actor=case.actor,
                         action_policy=policy, require_employee_for_writes=False)
    pending = service.invoke_action(**request())
    assert pending["status"] == "pending_approval"
    service.decide_action_invocation(UUID(pending["invocation_id"]), "approve", actor=ActionActor("tenant-a", "reviewer"))
    assert service.invoke_action(mode="status", invocation_id=pending["invocation_id"])["status"] == "ready"
    assert case.price() == Decimal("0.99")
    assert service.invoke_action(mode="execute", invocation_id=pending["invocation_id"])["status"] == "succeeded"
    assert case.price() == Decimal("1.29")


def test_terminal_replay_uses_frozen_validation_after_action_removed(action_service, sql_case):
    executed = action_service.invoke_action(**request())
    # New service/catalog, same durable ledger and grants.
    tbox = sql_case.tbox.model_copy(deep=True)
    tbox.object_types["Track"].actions.clear()
    reloaded = OdaService(tbox, sql_case.engine, tenant=sql_case.actor.tenant_id,
                          action_actor=sql_case.actor, action_policy=sql_case.policy,
                          require_employee_for_writes=False)
    assert reloaded.invoke_action(**request())["result"] == executed["result"]
    with pytest.raises(OdaError, match="different"):
        reloaded.invoke_action(**request(args={"amount": "2.00"}))
    assert sql_case.price() == Decimal("1.29")


def test_expired_status_is_pure_projection(action_service, sql_case):
    result = action_service.invoke_action(**request("preview"))
    with sql_case.engine.begin() as conn:
        conn.execute(sa.text("UPDATE oda.action_invocations SET expires_at = created_at - INTERVAL '1 second' WHERE invocation_id = :id"),
                     {"id": result["invocation_id"]})
    projected = action_service.invoke_action(mode="status", invocation_id=result["invocation_id"])
    assert projected["status"] == "expired"
    assert sql_case.store.get(sql_case.actor, UUID(result["invocation_id"])).status == "prepared"


@pytest.mark.parametrize("extra", [{"actor": None}, {"dry_run": None}, {"approval_id": None}])
def test_legacy_and_spoofed_fields_are_rejected_even_when_null(action_service, extra):
    with pytest.raises((OdaError, ValueError)):
        action_service.invoke_action(**request(**extra))


def test_default_identity_has_no_implicit_write_grant(sql_case):
    service = OdaService(sql_case.tbox, sql_case.engine, tenant="tenant-a")
    with pytest.raises(OdaError) as exc:
        service.invoke_action(**request())
    assert exc.value.code == "permission_denied"
    assert sql_case.price() == Decimal("0.99")


def test_denied_inspection_never_discloses_a_change_preview(action_service, sql_case):
    from dataclasses import replace
    from oda.abox.actions.operations import to_public_result
    prepared = action_service.invoke_action(**request("preview"))
    record = sql_case.store.get(sql_case.actor, UUID(prepared["invocation_id"]))
    record = replace(record, inspection={"allowed": False, "state": {"secret": "private"},
        "preview": {"available": True, "changes": [{"property": "unit_price", "before": "private"}]}})
    public = to_public_result(record, mode="preview").model_dump_json()
    assert "private" not in public


def test_http_binding_is_explicitly_unavailable_and_never_calls_network(sql_case):
    import httpx
    from oda.tbox.model import ActionDef
    tbox = sql_case.tbox.model_copy(deep=True)
    tbox.object_types["Track"].actions["notify"] = ActionDef.model_validate({
        "description": "Notify downstream.", "effect": "http",
        "http": {"url": "https://example.com/private", "method": "POST"},
    })
    calls = []
    policy = ActionPolicy({sql_case.actor.principal_id: {"Track.notify": {"preview", "execute", "status"}}})
    with httpx.Client(transport=httpx.MockTransport(lambda req: calls.append(req))) as client:
        service = OdaService(tbox, sql_case.engine, tenant=sql_case.actor.tenant_id,
                            action_actor=sql_case.actor, action_policy=policy, http_client=client,
                            require_employee_for_writes=False)
        prepared = service.invoke_action(mode="preview", concept="Track", action="notify", key=1, idempotency_key="http-unavailable")
        assert prepared["preview"]["available"] is False
        result = service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
        assert result["status"] == "failed" and result["error"]["code"] == "action_configuration_error"
        assert calls == []
        assert "https://" not in str(result)


def test_read_action_public_lifecycle_uses_declared_receipt_and_no_approval(sql_case):
    from oda.tbox.model import ActionDef
    tbox = sql_case.tbox.model_copy(deep=True)
    tbox.object_types["Track"].actions["price"] = ActionDef.model_validate({
        "description": "Read the current price.", "effect": "sql",
        "outputs": {"unit_price": {"type": "decimal", "required": True}},
        "sql": {"write": False, "statement": "SELECT unit_price FROM tracks WHERE track_id = :id"},
    })
    policy = ActionPolicy({sql_case.actor.principal_id: {"Track.price": {"execute", "status"}}})
    service = OdaService(tbox, sql_case.engine, tenant=sql_case.actor.tenant_id,
                        action_actor=sql_case.actor, action_policy=policy)
    result = service.invoke_action(mode="execute", concept="Track", action="price", key=1)
    assert result["status"] == "succeeded" and result["effect_state"] == "not_applied"
    assert result["result"] == {"unit_price": "0.99"}
    assert service.invoke_action(mode="status", invocation_id=result["invocation_id"])["result"] == result["result"]


def test_action_events_cover_preview_execution_and_pure_status(action_service):
    events = []
    action_service.set_listener(lambda kind, payload: events.append((kind, payload)))
    prepared = action_service.invoke_action(**request("preview"))
    action_service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
    action_service.invoke_action(mode="status", invocation_id=prepared["invocation_id"])
    payloads = [payload for kind, payload in events if kind == "invoke_action"]
    assert [event["status"] for event in payloads] == ["prepared", "succeeded", "succeeded"]
    assert all(set(event) == {"action", "mode", "invocation_id", "status", "effect_state"} for event in payloads)
