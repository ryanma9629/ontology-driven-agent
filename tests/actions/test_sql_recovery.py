"""Fenced recovery never repeats a SQL mutation or overrides a committed receipt."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Event

import pytest
import sqlalchemy as sa

from oda.abox.actions.contracts import ActionActor
from oda.errors import OdaError


def reconciler(case):
    from oda.abox.actions.recovery import ActionReconciler
    return ActionReconciler(case.engine, case.store, case.policy)


def test_crash_before_business_transaction_is_failed_and_stale_worker_fenced(sql_case):
    case = sql_case
    claimed = case.prepare()
    stats = reconciler(case).run_once(ActionActor("tenant-a", "operator"),
                                      now=claimed.lease_expires_at + timedelta(seconds=1), limit=10)
    assert stats == {"recovered": 1}
    saved = case.store.get(case.actor, claimed.invocation_id)
    assert (saved.status, saved.effect_state) == ("failed", "not_applied")
    late = case.provider().execute(case.actor, claimed)
    assert late == saved
    assert case.price() == Decimal("0.99")


def test_recovery_skips_active_business_transaction_even_after_lease(sql_case):
    case = sql_case
    claimed = case.prepare()
    in_transaction, release = Event(), Event()

    def pause_mutation(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("UPDATE tracks SET"):
            in_transaction.set()
            assert release.wait(timeout=10)

    sa.event.listen(case.engine, "before_cursor_execute", pause_mutation)
    try:
        with ThreadPoolExecutor(max_workers=1) as workers:
            future = workers.submit(case.provider().execute, case.actor, claimed)
            try:
                assert in_transaction.wait(timeout=10)
                stats = reconciler(case).run_once(ActionActor("tenant-a", "operator"),
                                                  now=claimed.lease_expires_at + timedelta(seconds=1), limit=10)
                assert stats == {"recovered": 0}
            finally:
                release.set()
            assert future.result(timeout=10).status == "succeeded"
    finally:
        sa.event.remove(case.engine, "before_cursor_execute", pause_mutation)
    assert case.price() == Decimal("1.29")


@pytest.mark.parametrize("actor", [ActionActor("tenant-b", "operator"), ActionActor("tenant-a", "service-agent")])
def test_recovery_requires_trusted_tenant_scoped_permission(sql_case, actor):
    case = sql_case
    claimed = case.prepare()
    if actor.tenant_id == "tenant-a":
        with pytest.raises(OdaError, match="not allowed"):
            reconciler(case).run_once(actor, now=claimed.lease_expires_at, limit=10)
    else:
        assert reconciler(case).run_once(actor, now=claimed.lease_expires_at, limit=10) == {"recovered": 0}
    assert case.store.get(case.actor, claimed.invocation_id).status == "running"
    assert case.price() == Decimal("0.99")


@pytest.mark.parametrize("commit_applied", [False, True])
def test_connection_failure_at_commit_is_resolved_from_atomic_ledger(sql_case, monkeypatch, commit_applied):
    case = sql_case
    claimed = case.prepare()
    actual_commit = case.engine.dialect.do_commit
    armed = True

    def lose_commit_ack(connection):
        nonlocal armed
        if armed:
            armed = False
            if commit_applied:
                actual_commit(connection)
            raise sa.exc.OperationalError("COMMIT", {}, RuntimeError("lost acknowledgement"))
        return actual_commit(connection)

    monkeypatch.setattr(case.engine.dialect, "do_commit", lose_commit_ack)
    final = case.provider().execute(case.actor, claimed)
    assert final.status == ("succeeded" if commit_applied else "failed")
    assert final.effect_state == ("applied" if commit_applied else "not_applied")
    assert case.price() == Decimal("1.29" if commit_applied else "0.99")
    assert case.store.get(case.actor, claimed.invocation_id).status == final.status
    assert case.provider().execute(case.actor, claimed).status == final.status
    assert case.price() == Decimal("1.29" if commit_applied else "0.99")


def test_unavailable_settlement_does_not_report_non_application(sql_case, monkeypatch):
    case = sql_case
    claimed = case.prepare()
    actual_commit = case.engine.dialect.do_commit
    committed = False

    def lose_commit_ack(connection):
        nonlocal committed
        actual_commit(connection)
        committed = True
        raise sa.exc.OperationalError("COMMIT", {}, RuntimeError("lost acknowledgement"))

    def unavailable(conn, cursor, statement, parameters, context, executemany):
        if committed:
            raise sa.exc.OperationalError("", {}, RuntimeError("database unavailable"))

    with monkeypatch.context() as patch:
        patch.setattr(case.engine.dialect, "do_commit", lose_commit_ack)
        sa.event.listen(case.engine, "before_cursor_execute", unavailable)
        try:
            with pytest.raises(OdaError) as error:
                case.provider().execute(case.actor, claimed)
            assert error.value.code == "action_outcome_unknown"
            assert error.value.details["invocation_id"] == str(claimed.invocation_id)
        finally:
            sa.event.remove(case.engine, "before_cursor_execute", unavailable)
    # Once connectivity returns, the committed receipt remains authoritative.
    assert case.store.get(case.actor, claimed.invocation_id).status == "succeeded"
    assert case.provider().execute(case.actor, claimed).status == "succeeded"
    assert case.price() == Decimal("1.29")


def test_recovery_never_resolves_non_sql_or_undue_attempts(sql_case):
    case = sql_case
    claimed = case.prepare()
    operator = ActionActor("tenant-a", "operator")
    assert reconciler(case).run_once(operator, now=claimed.updated_at, limit=10) == {"recovered": 0}
    with case.engine.begin() as conn:
        conn.execute(sa.text("UPDATE oda.action_invocations SET provider_kind = 'http' WHERE invocation_id = :id"),
                     {"id": str(claimed.invocation_id)})
    assert reconciler(case).run_once(operator, now=claimed.lease_expires_at, limit=10) == {"recovered": 0}
    assert case.store.get(case.actor, claimed.invocation_id).status == "running"
