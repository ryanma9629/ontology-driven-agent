"""Direct seams for the Action Invocation lifecycle."""

import sqlalchemy as sa

import httpx

from oda.abox.actions.contracts import ActionActor, ActionInspection, InvokeActionRequest
from oda.abox.actions.http import HttpActionAdapter, HttpOutcome
from oda.abox.actions.operations import ActionInvocationOperations, ActionOperations
from oda.abox.actions.policy import ActionPolicy
from oda.tbox.loader import parse_tbox


def test_invocation_operations_own_preparation_and_review_read_models(action_store) -> None:
    actor = ActionActor("tenant-a", "service-agent")
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "An audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {"track_id": {"type": "int", "description": "Identity."}},
                    "actions": {
                        "notify": {
                            "description": "Notify a downstream system.",
                            "effect": "http",
                            "http": {"url": "https://example.test/notify", "method": "POST"},
                        }
                    },
                }
            },
        }
    )
    operations = ActionInvocationOperations(
        tbox=tbox,
        schema_ver="schema-v1",
        tenant=actor.tenant_id,
        store=action_store,
        policy=ActionPolicy(
            {actor.principal_id: {"Track.notify": {"preview", "execute", "status"}}},
            reviewers={"reviewer"},
        ),
        emit=lambda *_args, **_kwargs: None,
    )

    request = InvokeActionRequest(
        mode="preview",
        concept="Track",
        action="notify",
        key=1,
        idempotency_key="direct-invocation",
    )
    result = operations.invoke(request, actor)
    replayed = operations.invoke(request, actor)

    listed = operations.list_for_review(ActionActor("tenant-a", "reviewer"))

    assert result.status == "prepared"
    assert replayed.invocation_id == result.invocation_id
    assert listed == [
        {
            **result.model_dump(mode="json"),
            "mode": "status",
            "requester": "service-agent",
            "args": {},
        }
    ]
    assert ActionOperations is ActionInvocationOperations

    table = "oda.action_invocations" if action_store.engine.dialect.name == "postgresql" else "action_invocations"
    expired_at = "CURRENT_TIMESTAMP - INTERVAL '1 second'" if action_store.engine.dialect.name == "postgresql" else "datetime('now', '-1 second')"
    with action_store.engine.begin() as connection:
        connection.execute(sa.text(f"UPDATE {table} SET expires_at = {expired_at}"))
    expired = operations.invoke(
        InvokeActionRequest(mode="execute", invocation_id=result.invocation_id),
        actor,
    )
    assert expired.status == "expired"


def test_invocation_operations_approve_without_dispatching_a_write(action_store) -> None:
    class InspectionOnlySqlProvider:
        def inspect(self, _resolved, _intent):
            return ActionInspection(allowed=True)

        def execute(self, _actor, _claimed):
            raise AssertionError("approval must not dispatch a business Action")

    actor = ActionActor("tenant-a", "service-agent")
    reviewer = ActionActor("tenant-a", "reviewer")
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "An audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {
                        "track_id": {"type": "int", "description": "Identity."},
                        "unit_price": {"type": "decimal", "description": "Price."},
                    },
                    "actions": {
                        "set_unit_price": {
                            "description": "Set a price.",
                            "effect": "sql",
                            "sql": {
                                "write": True,
                                "statement": "UPDATE tracks SET unit_price = :unit_price WHERE track_id = :id",
                            },
                            "inputs": {"unit_price": {"type": "decimal", "required": True}},
                        }
                    },
                }
            },
        }
    )
    operations = ActionInvocationOperations(
        tbox=tbox,
        schema_ver="schema-v1",
        tenant=actor.tenant_id,
        store=action_store,
        policy=ActionPolicy(
            {actor.principal_id: {"Track.set_unit_price": {"execute", "status"}}},
            reviewers={reviewer.principal_id},
        ),
        emit=lambda *_args, **_kwargs: None,
        sql_provider=InspectionOnlySqlProvider(),  # type: ignore[arg-type]
    )

    pending = operations.invoke(
        InvokeActionRequest(
            mode="execute",
            concept="Track",
            action="set_unit_price",
            key=1,
            args={"unit_price": "1.29"},
            idempotency_key="approval-only",
        ),
        actor,
    )
    approved = operations.decide(reviewer, pending.invocation_id, "approve")

    assert pending.status == "pending_approval"
    assert approved["status"] == "ready"


def test_invocation_operations_return_a_sql_provider_failure(action_store) -> None:
    class FailingSqlProvider:
        def inspect(self, _resolved, _intent):
            return ActionInspection(allowed=True)

        def execute(self, _actor, claimed):
            with action_store.engine.begin() as connection:
                return action_store.finish(
                    connection,
                    claimed,
                    status="failed",
                    effect_state="not_applied",
                    error={"code": "action_execution_failed"},
                )

    actor = ActionActor("tenant-a", "service-agent")
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "An audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {
                        "track_id": {"type": "int", "description": "Identity."},
                        "unit_price": {"type": "decimal", "description": "Price."},
                    },
                    "actions": {
                        "set_unit_price": {
                            "description": "Set a price.",
                            "effect": "sql",
                            "sql": {
                                "write": True,
                                "statement": "UPDATE tracks SET unit_price = :unit_price WHERE track_id = :id",
                            },
                            "inputs": {"unit_price": {"type": "decimal", "required": True}},
                        }
                    },
                }
            },
        }
    )
    operations = ActionInvocationOperations(
        tbox=tbox,
        schema_ver="schema-v1",
        tenant=actor.tenant_id,
        store=action_store,
        policy=ActionPolicy(
            {actor.principal_id: {"Track.set_unit_price": {"execute", "status"}}},
            preauthorized={actor.principal_id: {"Track.set_unit_price"}},
        ),
        emit=lambda *_args, **_kwargs: None,
        sql_provider=FailingSqlProvider(),  # type: ignore[arg-type]
    )

    result = operations.invoke(
        InvokeActionRequest(
            mode="execute",
            concept="Track",
            action="set_unit_price",
            key=1,
            args={"unit_price": "1.29"},
            idempotency_key="provider-failure",
        ),
        actor,
    )

    assert (result.status, result.effect_state) == ("failed", "not_applied")
    assert result.error == {"code": "action_execution_failed"}


def test_invocation_operations_reconcile_an_accepted_http_invocation(action_store) -> None:
    class AsyncAdapter(HttpActionAdapter):
        idempotency_header = "Idempotency-Key"

        def reconcile(self, _record, _resolved):
            return HttpOutcome.succeeded()

    actor = ActionActor("tenant-a", "service-agent")
    reconciler = ActionActor("tenant-a", "operator")
    adapter = AsyncAdapter(
        accepted_statuses=frozenset({202}),
        operation_handle_field="operation_id",
    )
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "An audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {"track_id": {"type": "int", "description": "Identity."}},
                    "actions": {
                        "submit_order": {
                            "description": "Submit a downstream order.",
                            "effect": "http",
                            "http": {"method": "POST", "url": "https://orders.example.test/orders"},
                        }
                    },
                }
            },
        }
    )
    calls = []
    client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: calls.append(request) or httpx.Response(202, json={"operation_id": "op-42"})
        )
    )
    operations = ActionInvocationOperations(
        tbox=tbox,
        schema_ver="schema-v1",
        tenant=actor.tenant_id,
        store=action_store,
        policy=ActionPolicy(
            {actor.principal_id: {"Track.submit_order": {"execute", "status"}}},
            preauthorized={actor.principal_id: {"Track.submit_order"}},
            reconcilers={reconciler.principal_id},
        ),
        emit=lambda *_args, **_kwargs: None,
        http_client=client,
        http_adapters={"Track.submit_order": adapter},
    )
    try:
        accepted = operations.invoke(
            InvokeActionRequest(
                mode="execute",
                concept="Track",
                action="submit_order",
                key=1,
                idempotency_key="accepted-once",
            ),
            actor,
        )
        table = "oda.action_invocations" if action_store.engine.dialect.name == "postgresql" else "action_invocations"
        lease_expires_at = "CURRENT_TIMESTAMP - INTERVAL '1 second'" if action_store.engine.dialect.name == "postgresql" else "datetime('now', '-1 second')"
        with action_store.engine.begin() as connection:
            connection.execute(sa.text(f"UPDATE {table} SET lease_expires_at = {lease_expires_at}"))
        report = operations.reconcile_http(reconciler)
        settled = operations.invoke(
            InvokeActionRequest(mode="status", invocation_id=accepted.invocation_id),
            actor,
        )
    finally:
        client.close()

    assert (accepted.status, accepted.effect_state) == ("running", "unknown")
    assert report == {"reconciled": 1, "still_running": 0}
    assert settled.status == "succeeded"
    assert len(calls) == 1
