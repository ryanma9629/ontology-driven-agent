"""Contract tests for the current A-Box query backend boundary."""

from __future__ import annotations

import sqlalchemy as sa
import pytest

from oda.abox.backends import ABoxQueryDiagnostics, ABoxSchemaIntrospection
from oda.abox.backends.relational import PostgresABoxBackend, PostgresABoxIntrospection
from oda.abox.actions.contracts import ActionActor
from oda.abox.actions.policy import ActionPolicy
from oda.abox.actions.store import migrate_action_metadata
from oda.application.service import OdaService
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
from oda.errors import OdaError
from oda.runtime.config import QueryConfig
from oda.tbox.loader import parse_tbox


def test_postgres_backend_preserves_current_modeled_sql_compilation_and_execution() -> None:
    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "Customer": {
                    "description": "A customer.",
                    "source": "customer",
                    "key": {"parts": ["customer_id"]},
                    "title": "customer_id",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                        "country": {"type": "string", "description": "Country."},
                    },
                }
            },
        }
    )
    catalog = compile_semantic_catalog(tbox, "backend-test")
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        with engine.begin() as connection:
            connection.execute(
                sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, country TEXT NOT NULL)")
            )
            connection.execute(sa.text("INSERT INTO customer VALUES (1, 'US'), (2, 'CA')"))

        backend = PostgresABoxBackend(engine)
        validated = parse_and_validate_modeled_sql(
            "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id",
            {},
            catalog,
            QueryConfig(max_rows=10, max_offset=20, max_response_bytes=1024),
        )
        compiled = backend.compile(validated, catalog)
        result = backend.execute(
            compiled,
            validated.bound_parameters,
            QueryConfig(max_rows=10, max_offset=20, max_response_bytes=1024),
        )

        assert backend.name == "postgresql"
        assert backend.dialect == "postgres"
        assert backend.diagnostic_sql(compiled).startswith("SELECT")
        assert result.items == [{"country": "US"}, {"country": "CA"}]
    finally:
        engine.dispose()


def test_postgres_capabilities_are_separate_from_the_required_query_contract() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        assert isinstance(PostgresABoxBackend(engine), ABoxQueryDiagnostics)
        assert isinstance(PostgresABoxIntrospection(engine), ABoxSchemaIntrospection)
    finally:
        engine.dispose()


def test_service_uses_an_injected_query_backend() -> None:
    class RecordingBackend:
        def __init__(self, delegate: PostgresABoxBackend) -> None:
            self._delegate = delegate
            self.compile_calls = 0
            self.execute_calls = 0

        def compile(self, validated, catalog):
            self.compile_calls += 1
            return self._delegate.compile(validated, catalog)

        def execute(self, compiled, parameters, query_config):
            self.execute_calls += 1
            return self._delegate.execute(compiled, parameters, query_config)

    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "Customer": {
                    "description": "A customer.",
                    "source": "customer",
                    "key": {"parts": ["customer_id"]},
                    "title": "customer_id",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                        "country": {"type": "string", "description": "Country."},
                    },
                }
            },
        }
    )
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        with engine.begin() as connection:
            connection.execute(sa.text("CREATE TABLE customer (customer_id INTEGER, country TEXT)"))
            connection.execute(sa.text("INSERT INTO customer VALUES (1, 'US')"))
        backend = RecordingBackend(PostgresABoxBackend(engine))
        service = OdaService(tbox, engine, query_backend=backend)
        traces: list[tuple[str, dict]] = []
        service.set_listener(lambda event, payload: traces.append((event, payload)))

        result = service.query("SELECT c.country AS country FROM Customer AS c")

        assert result["items"] == [{"country": "US"}]
        assert backend.compile_calls == 1
        assert backend.execute_calls == 1
        assert [payload for event, payload in traces if event == "query_abox"][0]["physical_sql"] == ""
        with pytest.raises(OdaError, match="does not support schema profiling") as exc_info:
            service.profile_abox_schema()
        assert exc_info.value.code == "unsupported_capability"
    finally:
        engine.dispose()


def test_service_uses_an_injected_abox_schema_introspection_capability() -> None:
    class RecordingIntrospection:
        def __init__(self) -> None:
            self.options: dict[str, object] | None = None

        def profile_schema(self, **options: object) -> dict:
            self.options = options
            return {"tables": []}

    tbox = parse_tbox({"version": 4, "object_types": {}})
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        introspection = RecordingIntrospection()
        service = OdaService(tbox, engine, abox_introspection=introspection)

        assert service.profile_abox_schema(sample_limit=0) == {"tables": []}
        assert introspection.options == {"sample_limit": 0}
    finally:
        engine.dispose()


def test_custom_query_backend_rejects_sql_actions_without_an_action_provider() -> None:
    class ReadOnlyBackend:
        def compile(self, validated, catalog):
            raise AssertionError("the Action must be rejected before query compilation")

        def execute(self, compiled, parameters, query_config):
            raise AssertionError("the Action must be rejected before query execution")

    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Customer": {
                    "description": "A customer.",
                    "source": "customer",
                    "key": {"parts": ["customer_id"]},
                    "title": "customer_id",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                    },
                    "actions": {
                        "lookup": {
                            "description": "Read one customer.",
                            "effect": "sql",
                            "sql": {
                                "write": False,
                                "statement": "SELECT customer_id FROM customer WHERE customer_id = :id",
                            },
                        }
                    },
                }
            },
        }
    )
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        actor = ActionActor("tenant", "service:tenant")
        policy = ActionPolicy({actor.principal_id: {"Customer.lookup": {"preview", "execute", "status"}}})
        service = OdaService(
            tbox,
            engine,
            tenant=actor.tenant_id,
            action_actor=actor,
            action_policy=policy,
            query_backend=ReadOnlyBackend(),
        )

        with pytest.raises(OdaError, match="does not support SQL Actions") as exc_info:
            service.invoke_action(mode="preview", concept="Customer", action="lookup", key=1)
        assert exc_info.value.code == "unsupported_capability"
    finally:
        engine.dispose()


def test_action_operations_crosses_the_sql_provider_seam_with_only_intent_and_claim() -> None:
    class ReadOnlyBackend:
        def compile(self, validated, catalog):
            raise AssertionError("the Action must be dispatched through the provider")

        def execute(self, compiled, parameters, query_config):
            raise AssertionError("the Action must be dispatched through the provider")

    class RecordingProvider:
        def __init__(self) -> None:
            self.inspections = []
            self.executions = []

        def inspect(self, resolved, intent):
            self.inspections.append((resolved, intent))
            from oda.abox.actions.contracts import ActionInspection
            return ActionInspection(allowed=True)

        def execute(self, actor, claimed):
            self.executions.append((actor, claimed))
            return claimed

    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Customer": {
                    "description": "A customer.",
                    "source": "customer",
                    "key": {"parts": ["customer_id"]},
                    "title": "customer_id",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                    },
                    "actions": {
                        "lookup": {
                            "description": "Read one customer.",
                            "effect": "sql",
                            "sql": {
                                "write": False,
                                "statement": "SELECT customer_id FROM customer WHERE customer_id = :id",
                            },
                        }
                    },
                }
            },
        }
    )
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        migrate_action_metadata(engine)
        actor = ActionActor("tenant", "service:tenant")
        provider = RecordingProvider()
        service = OdaService(
            tbox,
            engine,
            tenant=actor.tenant_id,
            action_actor=actor,
            action_policy=ActionPolicy(
                {actor.principal_id: {"Customer.lookup": {"preview", "execute", "status"}}}
            ),
            query_backend=ReadOnlyBackend(),
            sql_action_provider=provider,
        )

        prepared = service.invoke_action(
            mode="preview", concept="Customer", action="lookup", key=1, idempotency_key="provider-seam"
        )
        result = service.invoke_action(mode="execute", invocation_id=prepared["invocation_id"])

        assert result["status"] == "running"
        assert [(resolved.action_id, intent.target_key) for resolved, intent in provider.inspections] == [
            ("Customer.lookup", {"customer_id": 1})
        ]
        assert [(called_actor, str(claimed.invocation_id)) for called_actor, claimed in provider.executions] == [
            (actor, prepared["invocation_id"])
        ]
    finally:
        engine.dispose()
