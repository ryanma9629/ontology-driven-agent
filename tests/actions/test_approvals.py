"""Frozen approvals, expiry, authorization, and real database races."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import timedelta
from threading import Barrier

import pytest
import sqlalchemy as sa

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy, ApprovalService
from oda.abox.actions.validation import inspection_fingerprint
from oda.errors import OdaError

REVIEWER = ActionActor("tenant-a", "reviewer")


def approvals(store, intent, *, resolver=None):
    return ApprovalService(
        ActionPolicy(reviewers={"reviewer"}), store,
        resolve_current=resolver or (lambda tenant, concept, action: intent.resolved),
    )


def tables(engine):
    metadata = sa.MetaData(schema="oda" if engine.dialect.name == "postgresql" else None)
    return tuple(sa.Table(name, metadata, autoload_with=engine) for name in
                 ("action_invocations", "action_invocation_events"))


def test_approval_freezes_inspection_and_does_not_execute(
    action_engine, action_store, action_intent, action_inspection, action_now,
):
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE tracks (track_id INTEGER PRIMARY KEY, unit_price NUMERIC)")
        conn.exec_driver_sql("INSERT INTO tracks VALUES (1, 0.99)")
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    assert pending.inspection == asdict(action_inspection)
    assert pending.inspection_fingerprint == inspection_fingerprint(action_inspection)
    assert pending.inspected_at == action_now
    assert pending.expires_at == action_now + timedelta(seconds=900)
    assert len(pending.approval_fingerprint) == 64
    assert pending.validation_contract["inputs"] == action_intent.resolved.input_schema
    assert pending.validation_contract["outputs"] == action_intent.resolved.output_schema

    approved = approvals(action_store, action_intent).decide(
        REVIEWER, pending.invocation_id, "approve", now=action_now + timedelta(seconds=1),
    )
    assert (approved.status, approved.effect_state) == ("ready", "not_started")
    assert approved.reviewed_by == REVIEWER.principal_id
    assert approved.reviewed_at == action_now + timedelta(seconds=1)
    assert approved.approval_fingerprint == pending.approval_fingerprint
    with action_engine.connect() as conn:
        assert float(conn.exec_driver_sql("SELECT unit_price FROM tracks").scalar_one()) == 0.99
        _, events = tables(action_engine)
        decisions = conn.execute(sa.select(events.c.detail).where(events.c.status == "ready")).scalars().all()
        assert decisions == [{"event": "approve", "reviewer": "reviewer",
                              "approval_fingerprint": pending.approval_fingerprint}]


def test_replay_never_refreshes_inspection_or_deadline(action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    changed = replace(action_inspection, state={"unit_price": "2.99"})
    replay = action_store.mark_pending(action_intent, changed, now=action_now + timedelta(seconds=60))
    assert replay == pending
    action_inspection.state["unit_price"] = "8.99"
    assert action_store.get(pending.actor, pending.invocation_id).inspection["state"]["unit_price"] == "0.99"


def test_denied_inspection_cannot_request_approval(action_store, action_intent, action_inspection, action_now):
    with pytest.raises(OdaError, match="allowed inspection"):
        action_store.mark_pending(action_intent, replace(action_inspection, allowed=False), now=action_now)
    assert action_store.lookup_key(action_intent.actor, action_intent.idempotency_key) is None


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_expiry_is_persisted_at_exact_deadline(action_store, action_intent, action_inspection, action_now, decision):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    result = approvals(action_store, action_intent).decide(
        REVIEWER, pending.invocation_id, decision, now=action_now + timedelta(seconds=900),
    )
    assert (result.status, result.effect_state) == ("expired", "not_applied")
    assert result.reviewed_by is None
    assert action_store.get(pending.actor, pending.invocation_id).status == "expired"
    assert action_store.claim(pending.actor, pending.invocation_id, now=action_now) is None


def test_approved_but_unclaimed_operation_expires(action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    approvals(action_store, action_intent).decide(REVIEWER, pending.invocation_id, "approve", now=action_now)
    assert action_store.claim(pending.actor, pending.invocation_id, now=action_now + timedelta(seconds=900)) is None
    assert action_store.get(pending.actor, pending.invocation_id).status == "expired"


@pytest.mark.parametrize("field", ["schema_ver", "execution_ver"])
def test_changed_current_version_invalidates_pending(action_store, action_intent, action_inspection, action_now, field):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    current = replace(action_intent.resolved, **{field: "changed"})
    result = approvals(action_store, action_intent, resolver=lambda *args: current).decide(
        REVIEWER, pending.invocation_id, "approve", now=action_now,
    )
    assert (result.status, result.effect_state) == ("failed", "not_applied")
    assert result.reviewed_by is None
    assert action_store.claim(pending.actor, pending.invocation_id, now=action_now) is None


@pytest.mark.parametrize("field,value", [
    ("args", {"unit_price": "9.99"}), ("target_key", {"track_id": 2}),
    ("inspection", {"allowed": True, "state": {"unit_price": "9.99"}}),
    ("inspection_fingerprint", "0" * 64), ("schema_ver", "changed"),
    ("execution_ver", "changed"), ("approval_fingerprint", None),
    ("expires_at", None), ("validation_contract", {}),
])
def test_changed_frozen_binding_cannot_be_approved(
    action_engine, action_store, action_intent, action_inspection, action_now, field, value,
):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)

    def resolve_current(*args):
        # Simulate a changed ledger between management read and decision.
        ledger, _ = tables(action_engine)
        with action_engine.begin() as conn:
            conn.execute(sa.update(ledger).where(ledger.c.invocation_id == str(pending.invocation_id)).values({field: value}))
        return action_intent.resolved

    with pytest.raises(OdaError, match="binding"):
        approvals(action_store, action_intent, resolver=resolve_current).decide(
            REVIEWER, pending.invocation_id, "approve", now=action_now,
        )
    assert action_store.get(pending.actor, pending.invocation_id).status == "pending_approval"


@pytest.mark.parametrize("actor", [ActionActor("tenant-b", "reviewer"), ActionActor("tenant-a", "service-agent")])
def test_unauthorized_decision_cannot_change_state(action_store, action_intent, action_inspection, action_now, actor):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    with pytest.raises(OdaError):
        approvals(action_store, action_intent).decide(actor, pending.invocation_id, "approve", now=action_now)
    assert action_store.get(pending.actor, pending.invocation_id) == pending


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_decision_cannot_be_repeated_or_reversed(action_store, action_intent, action_inspection, action_now, decision):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    service = approvals(action_store, action_intent)
    decided = service.decide(REVIEWER, pending.invocation_id, decision, now=action_now)
    for retry in ("approve", "deny"):
        with pytest.raises(OdaError, match="already been decided"):
            service.decide(REVIEWER, pending.invocation_id, retry, now=action_now)
    assert action_store.get(pending.actor, pending.invocation_id) == decided
    if decision == "deny":
        assert decided.effect_state == "not_applied"


def test_racing_approve_and_deny_has_exactly_one_winner(action_engine, action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    barrier = Barrier(2)

    def resolve_current(*args):
        barrier.wait(timeout=10)
        return action_intent.resolved

    service = approvals(action_store, action_intent, resolver=resolve_current)

    def decide(decision):
        try:
            return service.decide(REVIEWER, pending.invocation_id, decision, now=action_now)
        except OdaError as exc:
            assert "already been decided" in str(exc)
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(decide, ["approve", "deny"]))
    assert sum(result is not None for result in results) == 1
    assert action_store.get(pending.actor, pending.invocation_id).status in {"ready", "denied"}
    _, events = tables(action_engine)
    with action_engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(events)).scalar_one() == 3


def test_decision_rolls_back_if_event_cannot_be_written(action_engine, action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)

    def fail_event(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO") and "action_invocation_events" in statement:
            raise RuntimeError("simulated event storage failure")

    sa.event.listen(action_engine, "before_cursor_execute", fail_event)
    try:
        with pytest.raises(RuntimeError, match="event storage failure"):
            approvals(action_store, action_intent).decide(REVIEWER, pending.invocation_id, "approve", now=action_now)
    finally:
        sa.event.remove(action_engine, "before_cursor_execute", fail_event)
    assert action_store.get(pending.actor, pending.invocation_id) == pending


def test_uninspected_reservation_cannot_gain_a_new_binding(action_store, action_intent, action_inspection, action_now):
    prepared = action_store.reserve(action_intent, now=action_now)
    with pytest.raises(OdaError, match="binding"):
        action_store.mark_pending(action_intent, action_inspection, now=action_now)
    assert action_store.get(prepared.actor, prepared.invocation_id) == prepared


def test_claim_rejects_cleared_approved_inspection(action_engine, action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    approvals(action_store, action_intent).decide(REVIEWER, pending.invocation_id, "approve", now=action_now)
    ledger, _ = tables(action_engine)
    with action_engine.begin() as conn:
        conn.execute(sa.update(ledger).where(ledger.c.invocation_id == str(pending.invocation_id)).values(inspection=None))
    with pytest.raises(OdaError, match="binding"):
        action_store.claim(pending.actor, pending.invocation_id, now=action_now)
    assert action_store.get(pending.actor, pending.invocation_id).status == "ready"


def test_execution_deadline_cannot_rebind_changed_prepared_evidence(
    action_engine, action_store, action_intent, action_inspection, action_now,
):
    prepared = action_store.reserve(action_intent, action_inspection, now=action_now)
    ledger, _ = tables(action_engine)
    with action_engine.begin() as conn:
        conn.execute(sa.update(ledger).where(ledger.c.invocation_id == str(prepared.invocation_id)).values(
            inspection={"allowed": True, "state": {"unit_price": "9.99"}},
        ))
    with pytest.raises(OdaError, match="binding"):
        action_store.mark_ready(
            prepared.actor, prepared.invocation_id,
            now=action_now, execution_seconds=60,
        )
    assert action_store.get(prepared.actor, prepared.invocation_id).status == "prepared"


def test_racing_claims_consume_approval_once(action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    approvals(action_store, action_intent).decide(REVIEWER, pending.invocation_id, "approve", now=action_now)
    barrier = Barrier(2)

    def claim(_):
        barrier.wait(timeout=10)
        return action_store.claim(pending.actor, pending.invocation_id, now=action_now)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(claim, range(2)))
    assert sum(result is not None for result in results) == 1
    assert next(result for result in results if result is not None).attempt_token is not None


def test_invalid_decision_is_rejected_before_resolving(action_store, action_intent, action_inspection, action_now):
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)

    def do_not_resolve(*args):
        pytest.fail("invalid decision must not resolve the Action")

    with pytest.raises(OdaError, match="approve or deny"):
        approvals(action_store, action_intent, resolver=do_not_resolve).decide(
            REVIEWER, pending.invocation_id, "execute", now=action_now,
        )
    assert action_store.get(pending.actor, pending.invocation_id) == pending


@pytest.mark.parametrize("initial_status", ["prepared", "pending_approval"])
def test_expired_request_retry_never_renews_approval(action_store, action_intent, action_inspection, action_now, initial_status):
    if initial_status == "prepared":
        first = action_store.reserve(action_intent, action_inspection, now=action_now)
    else:
        first = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    expired = action_store.mark_pending(action_intent, action_inspection, now=action_now + timedelta(seconds=900))
    assert (expired.status, expired.effect_state) == ("expired", "not_applied")
    assert expired.expires_at == first.expires_at
    assert action_store.get(first.actor, first.invocation_id) == expired


def test_reservation_rolls_back_if_event_cannot_be_written(action_engine, action_store, action_intent, action_inspection, action_now):
    def fail_event(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO") and "action_invocation_events" in statement:
            raise RuntimeError("simulated reservation event failure")

    sa.event.listen(action_engine, "before_cursor_execute", fail_event)
    try:
        with pytest.raises(RuntimeError, match="reservation event failure"):
            action_store.reserve(action_intent, action_inspection, now=action_now)
    finally:
        sa.event.remove(action_engine, "before_cursor_execute", fail_event)
    assert action_store.lookup_key(action_intent.actor, action_intent.idempotency_key) is None
    # The failed reservation must not permanently consume this idempotency key.
    pending = action_store.mark_pending(action_intent, action_inspection, now=action_now)
    assert pending.status == "pending_approval"


def test_racing_reservations_keep_one_complete_binding(action_engine, action_store, action_intent, action_inspection, action_now):
    barrier = Barrier(2)

    def reserve(_):
        barrier.wait(timeout=10)
        return action_store.reserve(action_intent, action_inspection, now=action_now)

    with ThreadPoolExecutor(max_workers=2) as workers:
        records = list(workers.map(reserve, range(2)))
    assert records[0] == records[1]
    assert records[0].approval_fingerprint is not None
    _, events = tables(action_engine)
    with action_engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(events)).scalar_one() == 1
