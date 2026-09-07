"""Action fixtures never use the application's business database.

Set ODA_ACTION_TEST_ADMIN_DSN to a PostgreSQL maintenance database to also
run against disposable databases created and removed by these tests.
"""

import os
from datetime import datetime, timezone
from uuid import uuid4

import pytest
import sqlalchemy as sa

from oda.abox.actions.contracts import ActionInspection, ActionPreview
from oda.abox.actions.store import InvocationStore, migrate_action_metadata


@pytest.fixture(params=["sqlite", "postgresql"])
def action_engine(request, tmp_path):
    admin_dsn = os.environ.get("ODA_ACTION_TEST_ADMIN_DSN")
    if request.param == "postgresql" and not admin_dsn:
        pytest.skip("set ODA_ACTION_TEST_ADMIN_DSN for disposable PostgreSQL tests")
    if request.param == "sqlite":
        engine = sa.create_engine(f"sqlite+pysqlite:///{tmp_path / 'actions.sqlite'}")
        try:
            migrate_action_metadata(engine)
            yield engine
        finally:
            engine.dispose()
        return

    name = "oda_action_test_" + uuid4().hex[:12]
    admin = sa.create_engine(admin_dsn, isolation_level="AUTOCOMMIT")
    engine = None
    created = False
    try:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        created = True
        engine = sa.create_engine(sa.make_url(admin_dsn).set(database=name))
        migrate_action_metadata(engine)
        yield engine
    finally:
        if engine is not None:
            engine.dispose()
        if created:
            with admin.connect() as conn:
                conn.exec_driver_sql(f'DROP DATABASE "{name}"')
        admin.dispose()


@pytest.fixture
def action_store(action_engine):
    return InvocationStore(action_engine)


@pytest.fixture
def action_now():
    return datetime(2026, 9, 3, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def action_inspection():
    return ActionInspection(
        allowed=True, state={"unit_price": "0.99"},
        preview=ActionPreview(available=True, changes=[
            {"property": "unit_price", "before": "0.99", "after": "1.29"}
        ]),
    )


@pytest.fixture
def action_intent():
    from oda.abox.actions.contracts import ActionActor, InvokeActionRequest
    from oda.abox.actions.validation import resolve_action, validate_intent
    from oda.tbox.loader import parse_tbox

    tbox = parse_tbox({"version": 2, "object_types": {"Track": {
        "description": "An audio track.", "source": "tracks",
        "key": {"parts": ["track_id"]}, "title": "track_id",
        "properties": {
            "track_id": {"type": "int", "description": "Identity."},
            "unit_price": {"type": "decimal", "description": "Price."},
        },
        "actions": {"set_unit_price": {
            "description": "Set price.", "idempotent": True,
            "inputs": {"unit_price": {"type": "decimal", "required": True}},
            "effect": "sql", "sql": {
                "write": True,
                "statement": "UPDATE tracks SET unit_price = :unit_price WHERE track_id = :id",
                "inspection_statement": "SELECT TRUE AS allowed FROM tracks WHERE track_id = :id",
            },
        }},
    }}})
    resolved = resolve_action(tbox, "schema-v1", "Track", "set_unit_price")
    return validate_intent(
        ActionActor("tenant-a", "service-agent"),
        InvokeActionRequest(mode="execute", concept="Track", action="set_unit_price",
                            key=1, args={"unit_price": "1.29"}, idempotency_key="price-once"),
        resolved,
    )


@pytest.fixture
def sql_case(action_engine, action_store):
    from types import SimpleNamespace
    from oda.abox.actions.contracts import ActionActor, InvokeActionRequest
    from oda.abox.actions.inspection import inspect_sql
    from oda.abox.actions.policy import ActionPolicy
    from oda.abox.actions.validation import resolve_action, validate_intent
    from oda.tbox.loader import parse_tbox

    if action_engine.dialect.name != "postgresql":
        pytest.skip("atomic SQL provider requires PostgreSQL")
    with action_engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE tracks (track_id INTEGER PRIMARY KEY, unit_price NUMERIC(10,2), enabled BOOLEAN NOT NULL)")
        conn.exec_driver_sql("INSERT INTO tracks VALUES (1, 0.99, TRUE), (2, 2.99, TRUE)")
    actor = ActionActor("tenant-a", "service-agent")
    tbox = parse_tbox({"version": 2, "object_types": {"Track": {
        "description": "An audio track.", "source": "tracks", "key": {"parts": ["track_id"]}, "title": "track_id",
        "properties": {"track_id": {"type": "int", "description": "Identity."},
                       "unit_price": {"type": "decimal", "description": "Price."}},
        "actions": {"increment_price": {
            "description": "Increment a track price.", "idempotent": False,
            "inputs": {"amount": {"type": "decimal", "required": True}},
            "outputs": {"unit_price": {"type": "decimal", "required": True}},
            "effect": "sql", "sql": {
                "write": True, "max_affected_rows": 1,
                "inspection_statement": "SELECT enabled AS allowed, jsonb_build_object('unit_price', unit_price::text, 'enabled', enabled) AS state FROM tracks WHERE track_id = :id",
                "statement": "UPDATE tracks SET unit_price = unit_price + :amount WHERE track_id = :id RETURNING unit_price",
            },
        }},
    }}})
    case = SimpleNamespace(engine=action_engine, store=action_store, actor=actor, tbox=tbox)
    case.current = resolve_action(tbox, "schema-v1", "Track", "increment_price")
    case.policy = ActionPolicy(
        {actor.principal_id: {"Track.increment_price": {"execute", "preview", "status"}}},
        preauthorized={actor.principal_id: {"Track.increment_price"}}, reconcilers={"operator"},
    )

    def prepare(*, key=None, prepared_at=None, approved=False):
        request = InvokeActionRequest(mode="execute", concept="Track", action="increment_price", key=1,
                                      args={"amount": "0.30"}, idempotency_key=key or str(uuid4()))
        intent = validate_intent(actor, request, case.current)
        inspection = inspect_sql(action_engine, case.current, intent)
        if approved:
            from oda.abox.actions.policy import ApprovalService
            prepared = action_store.mark_pending(intent, inspection, now=prepared_at)
            ApprovalService(ActionPolicy(reviewers={"reviewer"}), action_store,
                            resolve_current=lambda *args: case.current).decide(
                ActionActor(actor.tenant_id, "reviewer"), prepared.invocation_id, "approve",
            )
        else:
            prepared = action_store.reserve(intent, inspection, now=prepared_at)
            action_store.mark_ready(actor, prepared.invocation_id)
        return action_store.claim(actor, prepared.invocation_id)

    def provider(**options):
        from oda.abox.actions.sql_provider import PostgresSqlActionProvider
        return PostgresSqlActionProvider(
            action_engine,
            store=action_store,
            policy=case.policy,
            resolve_current=lambda *args: case.current,
            **options,
        )

    def price():
        with action_engine.connect() as conn:
            return conn.exec_driver_sql("SELECT unit_price FROM tracks WHERE track_id = 1").scalar_one()

    case.prepare, case.provider, case.price = prepare, provider, price
    return case
