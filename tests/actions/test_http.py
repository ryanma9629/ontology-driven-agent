"""Durable HTTP Action execution: explicit adapter, never an implicit retry."""

from __future__ import annotations

import json
from datetime import datetime as real_datetime

import httpx
import pytest
import sqlalchemy as sa

import oda.abox.actions.http as http_actions

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.http import HttpActionAdapter, HttpOutcome
from oda.abox.actions.policy import ActionPolicy
from oda.application.service import OdaService
from oda.errors import OdaError
from oda.tbox.model import ActionDef


class OrdersAdapter(HttpActionAdapter):
    version = "orders-v1"
    idempotency_header = "Idempotency-Key"


def _service(sql_case, handler, *, adapter=None, action=None, validity_periods=None, preauthorized=True):
    tbox = sql_case.tbox.model_copy(deep=True)
    tbox.object_types["Track"].actions["submit_order"] = action or ActionDef.model_validate({
        "description": "Submit a downstream order.",
        "inputs": {"amount": {"type": "decimal", "required": True}},
        "outputs": {"order_id": {"type": "string", "required": True}},
        "effect": "http",
        "http": {
            "method": "POST", "url": "https://orders.example.test/orders", "timeout": 8,
            "auth": {"header": "Authorization", "from": "orders_api"},
            "body_template": '{"track_id":"$id","amount":"$amount"}',
        },
    })
    policy = ActionPolicy(
        {sql_case.actor.principal_id: {"Track.submit_order": {"preview", "execute", "status"}}},
        preauthorized={sql_case.actor.principal_id: {"Track.submit_order"}} if preauthorized else {},
        reconcilers={"operator"},
        reviewers={"reviewer"},
        validity_periods=validity_periods,
    )
    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False)
    service = OdaService(tbox, sql_case.engine, tenant=sql_case.actor.tenant_id,
                         action_actor=sql_case.actor, action_policy=policy,
                         require_employee_for_writes=False,
                         http_client=client, http_secrets={"orders_api": "Bearer secret"},
                         http_adapters={"Track.submit_order": adapter or OrdersAdapter()})
    return service, client


def _request(**extra):
    return {"mode": "execute", "concept": "Track", "action": "submit_order", "key": 1,
            "args": {"amount": "12.30"}, "idempotency_key": "order-once", **extra}


def test_http_write_rejects_long_approval_period_without_fresh_target_validation(sql_case):
    calls = []
    service, client = _service(
        sql_case, lambda request: (calls.append(request) or httpx.Response(201)),
        validity_periods={"Track.submit_order": {"approval_seconds": 1800}}, preauthorized=False,
    )
    try:
        with pytest.raises(OdaError) as rejected:
            service.invoke_action(**_request(mode="preview"))
    finally:
        client.close()
    assert rejected.value.code == "action_configuration_error"
    assert calls == []


def test_http_write_rejects_post_approval_extension_without_fresh_target_validation(sql_case):
    service, client = _service(
        sql_case, lambda request: httpx.Response(201),
        validity_periods={"Track.submit_order": {"execution_seconds": 30}},
        preauthorized=False,
    )
    try:
        with pytest.raises(OdaError) as rejected:
            service.invoke_action(**_request(mode="preview"))
    finally:
        client.close()
    assert rejected.value.code == "action_configuration_error"


@pytest.mark.parametrize("fresh", [False, True])
def test_long_http_approval_revalidates_external_target_before_dispatch(sql_case, fresh):
    calls = []

    class ReinspectingAdapter(OrdersAdapter):
        def validate_frozen_target(self, record, resolved):
            assert record.inspection is not None
            return fresh

    service, client = _service(
        sql_case, lambda request: (calls.append(request) or httpx.Response(201, json={"order_id": "ord-7"})),
        adapter=ReinspectingAdapter(),
        validity_periods={"Track.submit_order": {"approval_seconds": 1800, "execution_seconds": 30}},
        preauthorized=False,
    )
    try:
        prepared = service.invoke_action(**_request(mode="preview"))
        pending = service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
        assert pending["status"] == "pending_approval"
        approved = service.decide_action_invocation(
            prepared["invocation_id"], "approve", actor=ActionActor("tenant-a", "reviewer"),
        )
        assert approved["status"] == "ready"
        result = service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
    finally:
        client.close()
    if fresh:
        assert result["status"] == "succeeded"
        assert len(calls) == 1
    else:
        assert result["status"] == "failed"
        assert result["error"]["code"] == "action_state_changed"
        assert calls == []


def test_http_validation_crossing_execution_deadline_does_not_dispatch(sql_case, monkeypatch):
    calls = []
    clock = {"now": None}

    class ClockDatetime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return clock["now"] or real_datetime.now(tz)

    class SlowValidationAdapter(OrdersAdapter):
        def validate_frozen_target(self, record, resolved):
            clock["now"] = record.execution_expires_at
            return True

    service, client = _service(
        sql_case, lambda request: (calls.append(request) or httpx.Response(201, json={"order_id": "ord-7"})),
        adapter=SlowValidationAdapter(),
        validity_periods={"Track.submit_order": {"execution_seconds": 30}},
        preauthorized=False,
    )
    try:
        prepared = service.invoke_action(**_request(mode="preview"))
        service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
        service.decide_action_invocation(
            prepared["invocation_id"], "approve", actor=ActionActor("tenant-a", "reviewer"),
        )
        monkeypatch.setattr(http_actions, "datetime", ClockDatetime)
        result = service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])
    finally:
        client.close()
    assert result["status"] == "failed"
    assert result["error"]["code"] == "action_expired"
    assert calls == []


def test_http_success_uses_registered_adapter_and_redacts_request_data(sql_case):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(201, json={"order_id": "ord-7", "ignored": "private"})

    service, client = _service(sql_case, handler)
    try:
        result = service.invoke_action(**_request())
    finally:
        client.close()
    assert result["status"] == "succeeded"
    assert result["effect_state"] == "applied"
    assert result["error"] is None, result
    assert result["result"] == {"order_id": "ord-7"}
    assert calls[0].headers["authorization"] == "Bearer secret"
    assert calls[0].headers["idempotency-key"] == "order-once"
    assert json.loads(calls[0].content) == {"track_id": 1, "amount": "12.30"}
    assert "secret" not in str(result) and "ignored" not in str(result)


def test_http_known_rejection_is_terminal_without_provider_body(sql_case):
    service, client = _service(sql_case, lambda request: httpx.Response(409, text="private conflict payload"))
    try:
        result = service.invoke_action(**_request())
    finally:
        client.close()
    assert (result["status"], result["effect_state"]) == ("failed", "not_applied")
    assert result["error"]["code"] == "action_rejected"
    assert "private conflict" not in str(result)


def test_http_timeout_becomes_unknown_and_same_invocation_is_not_redispatched(sql_case):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("simulated")

    service, client = _service(sql_case, handler)
    try:
        first = service.invoke_action(**_request())
        replay = service.invoke_action(mode="execute", invocation_id=first["invocation_id"])
    finally:
        client.close()
    assert first["status"] == replay["status"] == "unknown"
    assert first["effect_state"] == "unknown"
    assert len(calls) == 1


def test_http_write_requires_adapter_idempotency_contract_before_dispatch(sql_case):
    calls = []
    service, client = _service(sql_case, lambda request: calls.append(request), adapter=HttpActionAdapter())
    try:
        result = service.invoke_action(**_request())
    finally:
        client.close()
    assert (result["status"], result["effect_state"]) == ("failed", "not_applied")
    assert result["error"]["code"] == "action_configuration_error"
    assert calls == []


def test_http_async_acceptance_reconciles_without_resubmitting(sql_case):
    calls = []

    class AsyncOrdersAdapter(OrdersAdapter):
        version = "orders-v2"

        def reconcile(self, record, resolved):
            assert record.receipt["operation_handle"] == "op-42"
            return HttpOutcome.succeeded({"order_id": "ord-42"})

    def handler(request):
        calls.append(request)
        return httpx.Response(202, json={"operation_id": "op-42"})

    adapter = AsyncOrdersAdapter(accepted_statuses=frozenset({202}), operation_handle_field="operation_id")
    service, client = _service(sql_case, handler, adapter=adapter)
    try:
        accepted = service.invoke_action(**_request())
        with sql_case.engine.begin() as conn:
            conn.execute(sa.text("UPDATE oda.action_invocations SET lease_expires_at = CURRENT_TIMESTAMP - INTERVAL '1 second' WHERE invocation_id = :id"),
                         {"id": accepted["invocation_id"]})
        report = service.reconcile_http_actions(actor=type(sql_case.actor)("tenant-a", "operator"))
        settled = service.invoke_action(mode="status", invocation_id=accepted["invocation_id"])
    finally:
        client.close()
    assert accepted["status"] == "running"
    assert report == {"reconciled": 1, "still_running": 0}
    assert settled["status"] == "succeeded"
    assert settled["result"] == {"order_id": "ord-42"}
    assert len(calls) == 1


def test_confirmed_http_effect_with_invalid_output_is_success_without_result(sql_case):
    service, client = _service(sql_case, lambda request: httpx.Response(200, json={"order_id": 7}))
    try:
        result = service.invoke_action(**_request())
    finally:
        client.close()
    assert (result["status"], result["effect_state"]) == ("succeeded", "applied")
    assert result["result_available"] is False
    assert result["error"]["code"] == "output_validation_error"


def test_confirmed_http_response_over_budget_is_success_without_result(sql_case):
    from oda.runtime.config import ActionsConfig, OdaConfig
    calls = []
    tbox = sql_case.tbox.model_copy(deep=True)
    tbox.object_types["Track"].actions["submit_order"] = ActionDef.model_validate({
        "description": "Submit.", "effect": "http", "inputs": {},
        "outputs": {"order_id": {"type": "string", "required": True}},
        "http": {"url": "https://orders.example.test/orders"},
    })
    policy = ActionPolicy({sql_case.actor.principal_id: {"Track.submit_order": {"execute", "status"}}},
                          preauthorized={sql_case.actor.principal_id: {"Track.submit_order"}})
    client = httpx.Client(transport=httpx.MockTransport(lambda request: (calls.append(request) or httpx.Response(
        201, json={"order_id": "x", "padding": "x" * 128}))))
    service = OdaService(tbox, sql_case.engine, tenant=sql_case.actor.tenant_id,
                         action_actor=sql_case.actor, action_policy=policy, http_client=client,
                         require_employee_for_writes=False,
                         http_adapters={"Track.submit_order": OrdersAdapter()},
                         config=OdaConfig(actions=ActionsConfig(max_http_response_bytes=16)))
    try:
        result = service.invoke_action(mode="execute", concept="Track", action="submit_order", key=1,
                                       idempotency_key="small-budget")
    finally:
        client.close()
    assert (result["status"], result["effect_state"], result["result_available"]) == ("succeeded", "applied", False)
    assert result["error"]["code"] == "output_validation_error"
    assert len(calls) == 1


def test_unresolved_template_never_makes_a_request(sql_case):
    calls = []
    bad = ActionDef.model_validate({
        "description": "Bad binding.", "effect": "http", "inputs": {},
        "http": {"url": "https://orders.example.test/orders", "body_template": '{"missing":"$unknown"}'},
    })
    service, client = _service(sql_case, lambda request: calls.append(request), action=bad)
    try:
        result = service.invoke_action(mode="execute", concept="Track", action="submit_order", key=1,
                                       idempotency_key="bad-template")
    finally:
        client.close()
    assert result["status"] == "failed"
    assert result["error"]["code"] == "action_configuration_error"
    assert calls == []
