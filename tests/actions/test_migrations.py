"""Action upgrades preserve old records without granting legacy authorization."""

from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from oda.abox.actions import migrations
from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy, ApprovalService
from oda.abox.actions.store import InvocationStore, migrate_action_metadata
from oda.errors import OdaError


def migration_config(connection):
    config = Config()
    config.set_main_option("script_location", str(Path(migrations.__file__).parent))
    config.set_main_option("version_table", "oda_action_alembic_version")
    config.attributes["connection"] = connection
    return config


def test_upgrade_preserves_unbound_old_rows_but_cannot_approve_them(action_engine, action_intent, action_now):
    store = InvocationStore(action_engine)
    prepared = store.reserve(action_intent, now=action_now)
    schema = "oda" if action_engine.dialect.name == "postgresql" else None
    with action_engine.begin() as conn:
        command.downgrade(migration_config(conn), "0001_action_invocations")
        old = sa.Table("action_invocations", sa.MetaData(), schema=schema, autoload_with=conn)
        conn.execute(sa.update(old).values(status="pending_approval"))
    migrate_action_metadata(action_engine)
    migrate_action_metadata(action_engine)
    restored = store.get(prepared.actor, prepared.invocation_id)
    assert restored.args == prepared.args
    assert restored.request_fingerprint == prepared.request_fingerprint
    assert restored.inspection is None
    assert restored.approval_fingerprint is None
    assert restored.expires_at is None
    assert restored.execution_expires_at is None
    service = ApprovalService(ActionPolicy(reviewers={"reviewer"}), store,
                              resolve_current=lambda *args: action_intent.resolved)
    with pytest.raises(OdaError, match="binding"):
        service.decide(ActionActor("tenant-a", "reviewer"), restored.invocation_id, "approve", now=action_now)
    assert store.get(restored.actor, restored.invocation_id).status == "pending_approval"


def test_migrations_use_the_configured_version_table(action_engine):
    assert sa.inspect(action_engine).has_table("oda_action_alembic_version")


def test_migrations_do_not_use_business_alembic_history(tmp_path):
    engine = sa.create_engine(f"sqlite+pysqlite:///{tmp_path / 'business.sqlite'}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
            conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('business_revision')")
        migrate_action_metadata(engine)
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "business_revision"
    finally:
        engine.dispose()


def test_migrations_leave_legacy_action_tables_unmanaged(action_engine):
    schema = "oda" if action_engine.dialect.name == "postgresql" else None
    metadata = sa.MetaData()
    legacy_tables = [
        sa.Table(
            "action_audit",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("marker", sa.String, nullable=False),
            schema=schema,
        ),
        sa.Table(
            "action_approvals",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("marker", sa.String, nullable=False),
            schema=schema,
        ),
        sa.Table(
            "action_idempotency",
            metadata,
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("marker", sa.String, nullable=False),
            schema=schema,
        ),
    ]
    metadata.create_all(action_engine)
    with action_engine.begin() as conn:
        for table in legacy_tables:
            conn.execute(sa.insert(table).values(id=1, marker=table.name))

    migrate_action_metadata(action_engine)
    migrate_action_metadata(action_engine)

    with action_engine.connect() as conn:
        inspector = sa.inspect(conn)
        for table in legacy_tables:
            assert inspector.has_table(table.name, schema=schema)
            assert conn.execute(sa.select(table.c.marker)).scalar_one() == table.name


def test_early_default_table_history_is_adopted_without_losing_records(action_engine, action_intent, action_now):
    record = InvocationStore(action_engine).reserve(action_intent, now=action_now)
    with action_engine.begin() as conn:
        command.downgrade(migration_config(conn), "0001_action_invocations")
        conn.exec_driver_sql("ALTER TABLE oda_action_alembic_version RENAME TO alembic_version")
        if action_engine.dialect.name == "postgresql":
            # PostgreSQL table rename retains the old constraint/index name.
            # Match the name the original default Alembic table actually used.
            conn.exec_driver_sql(
                "ALTER TABLE alembic_version RENAME CONSTRAINT oda_action_alembic_version_pkc TO alembic_version_pkc"
            )
    migrate_action_metadata(action_engine)
    restored = InvocationStore(action_engine).get(record.actor, record.invocation_id)
    assert restored.request_fingerprint == record.request_fingerprint
    assert restored.approval_fingerprint is None
    with action_engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT version_num FROM oda_action_alembic_version").scalar_one() == "0005_execution_deadline"
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == "0001_action_invocations"
