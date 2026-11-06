"""Direct tests for the Modeled query operations seam."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from uuid import UUID

import pytest
import sqlalchemy as sa

from oda.abox.backends.relational import PostgresABoxBackend
from oda.abox.modeled_sql.catalog import SemanticCatalog, compile_semantic_catalog
from oda.abox.modeled_sql.operations import ModeledQueryOperations, _query_fingerprint
from oda.errors import OdaError
from oda.runtime.config import DEFAULT_CONFIG, OdaConfig
from oda.tbox.loader import parse_tbox


@dataclass(frozen=True)
class _OperationsHarness:
    catalog: SemanticCatalog
    backend: PostgresABoxBackend
    engine: sa.Engine
    snapshot_hash: str

    def operations(self, config: OdaConfig = DEFAULT_CONFIG) -> ModeledQueryOperations:
        return ModeledQueryOperations(
            catalog=self.catalog,
            backend=self.backend,
            config=config,
            snapshot_hash=self.snapshot_hash,
            emit=lambda *_args, **_kwargs: None,
        )


@pytest.fixture
def harness() -> _OperationsHarness:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT)")
        )
        connection.execute(sa.text("INSERT INTO customer (customer_id, name) VALUES (1, 'Ada')"))
    tbox = parse_tbox(
        {
            "version": 3,
            "object_types": {
                "Customer": {
                    "description": "A customer.",
                    "source": "customer",
                    "key": {"parts": ["customer_id"]},
                    "title": "name",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                        "name": {"type": "string", "description": "Name."},
                    },
                }
            },
        }
    )
    snapshot_hash = "operations-test"
    return _OperationsHarness(
        catalog=compile_semantic_catalog(tbox, snapshot_hash),
        backend=PostgresABoxBackend(engine),
        engine=engine,
        snapshot_hash=snapshot_hash,
    )


def test_operations_validate_without_database_io(harness, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        pytest.fail("static validation must not access the database")

    monkeypatch.setattr(harness.engine, "connect", forbidden)
    result = harness.operations().query(
        "SELECT c.name AS name FROM Customer AS c WHERE c.customer_id = :id LIMIT 2",
        {"id": 1},
        mode="validate",
        include_refs=True,
    )

    preflight_id = result.pop("preflight_id")
    assert isinstance(preflight_id, str) and preflight_id
    assert result == {
        "mode": "validate",
        "valid": True,
        "validation_scope": "static",
        "schema_ver": harness.snapshot_hash,
        "columns": [{"name": "name", "type": "string"}],
        "effective_limit": 2,
    }


def test_preflight_executes_the_validated_query_and_rejects_another_principal(harness) -> None:
    operations = harness.operations()
    validated = operations.query(
        "SELECT c.name AS name FROM Customer AS c WHERE c.customer_id = :id LIMIT 2",
        {"id": 1}, mode="validate", principal="caller:a",
    )
    token = validated["preflight_id"]
    with pytest.raises(OdaError) as rejected:
        operations.query(None, preflight_id=token, principal="caller:b")
    assert rejected.value.code == "preflight_authorization_rejected"
    result = operations.query(None, preflight_id=token, principal="caller:a")
    assert result["items"] == [{"name": "Ada"}]
    assert result["metadata"]["schema_ver"] == harness.snapshot_hash
    with pytest.raises(OdaError) as reused:
        operations.query(None, preflight_id=token, principal="caller:a")
    assert reused.value.code == "preflight_authorization_rejected"


def test_preflight_rejects_changed_execution_arguments(harness) -> None:
    operations = harness.operations()
    token = operations.query("SELECT c.name AS name FROM Customer AS c", mode="validate")["preflight_id"]
    with pytest.raises(OdaError) as rejected:
        operations.query("SELECT c.name AS name FROM Customer AS c", preflight_id=token)
    assert rejected.value.code == "preflight_authorization_rejected"


def test_preflight_rejects_expired_or_changed_budget(harness, monkeypatch) -> None:
    import oda.abox.modeled_sql.operations as module

    clock = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: clock[0])
    config = DEFAULT_CONFIG.model_copy(deep=True)
    operations = harness.operations(config)
    token = operations.query("SELECT c.name AS name FROM Customer AS c", mode="validate")["preflight_id"]
    config.query.max_response_bytes -= 1
    with pytest.raises(OdaError) as changed:
        operations.query(None, preflight_id=token)
    assert changed.value.code == "preflight_authorization_rejected"
    config.query.max_response_bytes += 1
    clock[0] = 221.0
    with pytest.raises(OdaError) as expired:
        operations.query(None, preflight_id=token)
    assert expired.value.code == "preflight_authorization_rejected"


def test_preflight_can_retry_after_backend_failure(harness, monkeypatch) -> None:
    operations = harness.operations()
    token = operations.query("SELECT c.name AS name FROM Customer AS c", mode="validate")["preflight_id"]
    original_execute = harness.backend.execute
    calls = 0

    def fail_once(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise OdaError("db_error", "temporary database failure")
        return original_execute(*args, **kwargs)

    monkeypatch.setattr(harness.backend, "execute", fail_once)
    with pytest.raises(OdaError) as failed:
        operations.query(None, preflight_id=token)
    assert failed.value.code == "db_error"
    assert operations.query(None, preflight_id=token)["items"] == [{"name": "Ada"}]


@pytest.mark.parametrize("mode", ["execute", "validate"])
def test_operations_reject_stale_schema_before_compilation(harness, mode) -> None:
    with pytest.raises(OdaError) as error:
        harness.operations().query("invalid SQL", mode=mode, expected_schema_ver="old")

    assert error.value.code == "schema_version_mismatch"
    assert error.value.details["failure_stage"] == "schema_precondition"


def test_operations_share_semantic_diagnostics_between_query_modes(harness) -> None:
    errors = []
    for mode in ("execute", "validate"):
        with pytest.raises(OdaError) as error:
            harness.operations().query("SELECT c.name FROM Customer AS c", mode=mode)
        errors.append((error.value.code, error.value.message, error.value.details))

    assert errors[0] == errors[1]
    assert errors[0][2]["failure_stage"] == "semantic_validation"


def test_operations_reject_invalid_query_modes(harness) -> None:
    with pytest.raises(OdaError, match="mode"):
        harness.operations().query("SELECT c.name AS name FROM Customer AS c", mode="anything")


def test_operations_apply_the_configured_response_byte_budget(harness) -> None:
    config = DEFAULT_CONFIG.model_copy(
        update={"query": DEFAULT_CONFIG.query.model_copy(update={"max_response_bytes": 30})}
    )
    result = harness.operations(config).query("SELECT c.name AS name FROM Customer AS c")

    assert result["items"] == []
    assert result["truncated"] is True
    assert result["metadata"]["columns"] == [{"name": "name", "type": "string"}]
    assert result["metadata"]["truncation_reasons"] == ["response_bytes"]


def test_public_query_rejects_internal_vocabulary_while_exploration_executes_generated_sql(harness) -> None:
    operations = harness.operations()
    sql = "SELECT c.__oda_customer_id AS id FROM Customer AS c"

    with pytest.raises(OdaError) as error:
        operations.query(sql)
    assert error.value.details["repair_class"] == "internal_key_restricted"

    _, _, result = operations._execute_exploration(
        "SELECT c.name AS name FROM Customer AS c"
    )
    assert result.items == [{"name": "Ada"}]


def test_query_fingerprint_supports_all_typed_parameter_scalars() -> None:
    parameters = {
        "minimum": Decimal("0.99"),
        "released_on": date(2026, 8, 26),
        "observed_at": datetime(2026, 8, 26, 12, 30),
        "cutoff": time(12, 30),
        "external_id": UUID("00000000-0000-0000-0000-000000000001"),
    }
    sql = "SELECT t.track_id AS track_id FROM Track AS t WHERE t.unit_price >= :minimum"

    assert _query_fingerprint(sql, parameters, "snapshot") == _query_fingerprint(
        sql,
        parameters,
        "snapshot",
    )
