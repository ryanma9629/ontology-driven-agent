"""Real PostgreSQL effects, atomic receipts, and pre-dispatch safety gates."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

import pytest
import sqlalchemy as sa

from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.abox.actions.validation import resolve_action
from oda.errors import OdaError
from oda.tbox.model import ParamDef

def test_sql_commit_records_effect_and_receipt_together(sql_case):
    case = sql_case
    claimed = case.prepare()
    completed = case.provider().execute(case.actor, claimed)
    assert completed.status == "succeeded"
    assert case.price() == Decimal("1.29")
    saved = case.store.get(case.actor, claimed.invocation_id)
    assert saved.receipt["result"] == {"unit_price": "1.29"}
    assert saved.receipt["effect_state"] == "applied"
    assert saved.receipt["affected_rows"] == 1
    with case.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM oda.action_invocation_events WHERE status = 'succeeded'").scalar_one() == 1


def test_two_workers_never_increment_one_invocation_twice(sql_case):
    case = sql_case
    claimed = case.prepare()
    barrier = Barrier(2)

    def run(_):
        barrier.wait(timeout=10)
        return case.provider().execute(case.actor, claimed)

    with ThreadPoolExecutor(max_workers=2) as workers:
        records = list(workers.map(run, range(2)))
    assert all(record.status == "succeeded" for record in records)
    assert case.price() == Decimal("1.29")


@pytest.mark.parametrize("change", ["price", "membership", "permission", "schema", "binding"])
def test_changed_preconditions_prevent_dispatch(sql_case, change):
    case = sql_case
    claimed = case.prepare()
    expected_price = Decimal("0.99")
    if change == "price":
        with case.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE tracks SET unit_price = 4.99 WHERE track_id = 1")
        expected_price = Decimal("4.99")
    elif change == "membership":
        with case.engine.begin() as conn:
            conn.exec_driver_sql("UPDATE tracks SET enabled = FALSE WHERE track_id = 1")
    elif change == "permission":
        case.policy = ActionPolicy()
    else:
        case.current = replace(case.current, **{"schema_ver" if change == "schema" else "execution_ver": "changed"})
    failed = case.provider().execute(case.actor, claimed)
    assert (failed.status, failed.effect_state) == ("failed", "not_applied")
    assert failed.error["code"] in {"action_state_changed", "permission_denied", "schema_drift", "action_precondition_failed"}
    assert case.price() == expected_price


@pytest.mark.parametrize("statement", [
    "UPDATE tracks SET unit_price = unit_price + :amount RETURNING unit_price",
    "UPDATE tracks SET unit_price = unit_price + :amount WHERE track_id = :id RETURNING track_id AS wrong_output",
    "UPDATE tracks SET unit_price = 1 / 0 WHERE track_id = :id RETURNING unit_price",
])
def test_invalid_result_or_budget_rolls_back_business_write(sql_case, statement):
    case = sql_case
    case.tbox.object_types["Track"].actions["increment_price"].sql.statement = statement
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    failed = case.provider().execute(case.actor, case.prepare())
    assert (failed.status, failed.effect_state) == ("failed", "not_applied")
    assert failed.receipt is None
    assert case.price() == Decimal("0.99")
    assert "UPDATE" not in str(failed.error)


def test_failure_writing_success_event_rolls_back_business_effect(sql_case):
    case = sql_case
    claimed = case.prepare()

    def fail_success_event(conn, cursor, statement, parameters, context, executemany):
        if statement.startswith("INSERT INTO oda.action_invocation_events") and parameters.get("status") == "succeeded":
            raise RuntimeError("simulated receipt storage failure")

    sa.event.listen(case.engine, "before_cursor_execute", fail_success_event)
    try:
        failed = case.provider().execute(case.actor, claimed)
    finally:
        sa.event.remove(case.engine, "before_cursor_execute", fail_success_event)
    assert (failed.status, failed.effect_state) == ("failed", "not_applied")
    assert case.price() == Decimal("0.99")


def test_old_completed_receipt_replays_without_current_definition(sql_case):
    case = sql_case
    claimed = case.prepare()
    first = case.provider().execute(case.actor, claimed)
    case.current = None
    replay = case.provider().execute(case.actor, claimed)
    assert replay.receipt == first.receipt
    assert replay.status == "succeeded"
    assert case.price() == Decimal("1.29")


def test_another_actor_or_attempt_cannot_dispatch(sql_case):
    case = sql_case
    claimed = case.prepare()
    with pytest.raises(OdaError):
        case.provider().execute(ActionActor("tenant-b", case.actor.principal_id), claimed)
    with pytest.raises(OdaError):
        case.provider().execute(case.actor, replace(claimed, attempt_token=uuid4()))
    assert case.price() == Decimal("0.99")
    assert case.store.get(case.actor, claimed.invocation_id).status == "running"


@pytest.mark.parametrize("mutating_function", [False, True])
def test_read_action_uses_database_read_only_enforcement(sql_case, mutating_function):
    case = sql_case
    action = case.tbox.object_types["Track"].actions["increment_price"]
    action.sql.write = False
    if mutating_function:
        with case.engine.begin() as conn:
            conn.exec_driver_sql("""CREATE FUNCTION mutate_price(key_id INTEGER) RETURNS NUMERIC
                LANGUAGE plpgsql AS $$ BEGIN
                UPDATE tracks SET unit_price = 9.99 WHERE track_id = key_id;
                RETURN 9.99; END $$""")
        action.sql.statement = "SELECT mutate_price(:id) AS unit_price"
    else:
        action.sql.statement = "SELECT unit_price FROM tracks WHERE track_id = :id"
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    finished = case.provider().execute(case.actor, case.prepare())
    assert finished.status == ("failed" if mutating_function else "succeeded")
    assert finished.effect_state == "not_applied"
    assert case.price() == Decimal("0.99")
    if not mutating_function:
        assert finished.receipt["result"] == {"unit_price": "0.99"}


def test_procedure_reports_reviewed_effect_budget(sql_case):
    case = sql_case
    with case.engine.begin() as conn:
        conn.exec_driver_sql("""CREATE PROCEDURE increment_price(
            IN key_id INTEGER, IN amount NUMERIC, INOUT unit_price NUMERIC, INOUT _oda_affected_rows INTEGER)
            LANGUAGE plpgsql AS $$ BEGIN
            UPDATE tracks AS t SET unit_price = t.unit_price + amount WHERE track_id = key_id
                RETURNING t.unit_price INTO unit_price;
            GET DIAGNOSTICS _oda_affected_rows = ROW_COUNT;
            END $$""")
    action = case.tbox.object_types["Track"].actions["increment_price"]
    action.sql = action.sql.model_copy(update={"statement": None, "procedure": "CALL public.increment_price(:id, :amount, NULL, NULL)"})
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    result = case.provider().execute(case.actor, case.prepare())
    assert result.status == "succeeded", result.error
    assert result.receipt["result"] == {"unit_price": "1.29"}
    assert result.receipt["affected_rows"] == 1
    assert case.price() == Decimal("1.29")


def test_output_size_limit_rolls_back_before_commit(sql_case):
    case = sql_case
    failed = case.provider(max_output_bytes=32).execute(case.actor, case.prepare())
    assert failed.error["code"] == "action_output_budget_exceeded"
    assert failed.status == "failed"
    assert case.price() == Decimal("0.99")


@pytest.mark.parametrize("statement", [
    "UPDATE tracks SET unit_price = 9.99; COMMIT",
    "CREATE TABLE unwanted_effect (id INTEGER)",
    "DELETE FROM oda.action_invocations WHERE invocation_id IS NOT NULL",
])
def test_unsupported_sql_is_rejected_without_business_effect(sql_case, statement):
    case = sql_case
    case.tbox.object_types["Track"].actions["increment_price"].sql.statement = statement
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    failed = case.provider().execute(case.actor, case.prepare())
    assert failed.status == "failed"
    assert failed.error["code"] == "action_configuration_error"
    assert case.price() == Decimal("0.99")


def test_related_membership_change_invalidates_inspection(sql_case):
    case = sql_case
    with case.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE memberships (track_id INTEGER, group_id INTEGER)")
    case.tbox.object_types["Track"].actions["increment_price"].sql.inspection_statement = (
        "SELECT TRUE AS allowed, jsonb_build_object('members', count(*)) AS state FROM memberships WHERE track_id = :id"
    )
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    claimed = case.prepare()
    with case.engine.begin() as conn:
        conn.exec_driver_sql("INSERT INTO memberships VALUES (1, 7)")
    failed = case.provider().execute(case.actor, claimed)
    assert failed.error["code"] == "action_state_changed"
    assert case.price() == Decimal("0.99")


def test_native_postgresql_scalar_outputs_are_serialized_without_weakening_inputs(sql_case):
    case = sql_case
    action = case.tbox.object_types["Track"].actions["increment_price"]
    action.outputs = {name: ParamDef(type=kind, required=True) for name, kind in
                      [("day", "date"), ("at", "datetime"), ("clock", "time"), ("ref", "uuid")]}
    action.sql.statement = (
        "UPDATE tracks SET unit_price = unit_price + :amount WHERE track_id = :id RETURNING "
        "DATE '2026-09-03' AS day, TIMESTAMP '2026-09-03 12:34:56' AS at, "
        "TIME '12:34:56' AS clock, UUID 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa' AS ref"
    )
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    completed = case.provider().execute(case.actor, case.prepare())
    assert completed.status == "succeeded", completed.error
    assert completed.receipt["result"] == {
        "day": "2026-09-03", "at": "2026-09-03T12:34:56", "clock": "12:34:56",
        "ref": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    }
    assert case.price() == Decimal("1.29")


def test_misrouted_non_sql_attempt_cannot_be_marked_not_applied(sql_case):
    case = sql_case
    claimed = case.prepare()
    with case.engine.begin() as conn:
        conn.execute(sa.text("UPDATE oda.action_invocations SET provider_kind = 'http' WHERE invocation_id = :id"),
                     {"id": str(claimed.invocation_id)})
    with pytest.raises(OdaError, match="SQL"):
        case.provider().execute(case.actor, claimed)
    saved = case.store.get(case.actor, claimed.invocation_id)
    assert (saved.status, saved.effect_state) == ("running", "not_started")


@pytest.mark.parametrize("deadline", ["expires_at", "lease_expires_at"])
def test_inspection_cannot_outlive_dispatch_authorization(sql_case, monkeypatch, deadline):
    import oda.abox.actions.sql as sql_module
    case = sql_case
    # For invocation expiry, claim late enough that its lease is still valid
    # after the original 900-second preparation deadline passes.
    prepared_at = datetime.now(timezone.utc) - timedelta(seconds=890) if deadline == "expires_at" else None
    claimed = case.prepare(prepared_at=prepared_at)
    crossed_deadline = False

    class Clock:
        @staticmethod
        def now(tz):
            return (getattr(claimed, deadline) + timedelta(seconds=1)) if crossed_deadline else datetime.now(tz)

    def advance_clock(conn, cursor, statement, parameters, context, executemany):
        nonlocal crossed_deadline
        if statement.startswith("SELECT enabled AS allowed"):
            crossed_deadline = True

    monkeypatch.setattr(sql_module, "datetime", Clock)
    sa.event.listen(case.engine, "before_cursor_execute", advance_clock)
    try:
        failed = case.provider().execute(case.actor, claimed)
    finally:
        sa.event.remove(case.engine, "before_cursor_execute", advance_clock)
    assert (failed.status, failed.effect_state) == ("failed", "not_applied")
    assert failed.error["code"] == ("action_expired" if deadline == "expires_at" else "action_attempt_expired")
    assert case.price() == Decimal("0.99")


def test_nested_dml_cannot_bypass_the_direct_effect_budget(sql_case):
    case = sql_case
    with case.engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE memberships (track_id INTEGER)")
        conn.exec_driver_sql("INSERT INTO memberships VALUES (1), (2)")
    case.tbox.object_types["Track"].actions["increment_price"].sql.statement = (
        "WITH removed AS (DELETE FROM memberships RETURNING track_id) "
        "UPDATE tracks SET unit_price = unit_price + :amount WHERE track_id = :id RETURNING unit_price"
    )
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    failed = case.provider().execute(case.actor, case.prepare())
    assert failed.status == "failed"
    assert failed.error["code"] == "action_configuration_error"
    assert case.price() == Decimal("0.99")
    with case.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT count(*) FROM memberships").scalar_one() == 2


def test_statement_timeout_rolls_back_without_retry(sql_case):
    case = sql_case
    case.tbox.object_types["Track"].actions["increment_price"].sql.statement = (
        "UPDATE tracks SET unit_price = unit_price + :amount + (SELECT 0 FROM pg_sleep(0.25)) "
        "WHERE track_id = :id RETURNING unit_price"
    )
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    claimed = case.prepare()
    failed = case.provider(statement_timeout_ms=50).execute(case.actor, claimed)
    assert (failed.status, failed.effect_state) == ("failed", "not_applied")
    assert case.price() == Decimal("0.99")
    assert case.provider().execute(case.actor, claimed).status == "failed"
    assert case.price() == Decimal("0.99")


def test_preparation_inspection_rejects_data_modifying_cte(sql_case):
    case = sql_case
    case.tbox.object_types["Track"].actions["increment_price"].sql.inspection_statement = (
        "WITH changed AS (UPDATE tracks SET unit_price = 9.99 RETURNING unit_price) "
        "SELECT TRUE AS allowed, '{}'::jsonb AS state FROM changed"
    )
    case.current = resolve_action(case.tbox, "schema-v1", "Track", "increment_price")
    with pytest.raises(OdaError) as error:
        case.prepare()
    assert error.value.code == "action_configuration_error"
    assert case.price() == Decimal("0.99")


def test_revoked_preauthorization_cannot_use_unreviewed_ready_record(sql_case):
    case = sql_case
    claimed = case.prepare()
    case.policy = ActionPolicy({case.actor.principal_id: {"Track.increment_price": {"execute"}}})
    failed = case.provider().execute(case.actor, claimed)
    assert failed.status == "failed"
    assert failed.error["code"] == "permission_denied"
    assert case.price() == Decimal("0.99")


def test_trusted_approval_allows_execution_without_preauthorization(sql_case):
    case = sql_case
    case.policy = ActionPolicy({case.actor.principal_id: {"Track.increment_price": {"execute"}}})
    claimed = case.prepare(approved=True)
    assert case.price() == Decimal("0.99")
    succeeded = case.provider().execute(case.actor, claimed)
    assert succeeded.status == "succeeded"
    assert succeeded.reviewed_by == "reviewer"
    assert case.price() == Decimal("1.29")
