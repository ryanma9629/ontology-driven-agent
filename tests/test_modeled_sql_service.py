"""Modeled SQL integration coverage for the transport-agnostic service."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from oda.application.service import OdaService
from oda.errors import OdaError
from oda.tbox.loader import parse_tbox


def test_validation_compiles_without_database_io(service, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("static validation must not access the database")

    monkeypatch.setattr(service._engine, "connect", forbidden)
    result = service.query(
        "SELECT c.name AS name FROM Customer AS c WHERE c.customer_id = :id LIMIT 2",
        {"id": 1}, mode="validate", include_refs=True,
    )
    assert result == {
        "mode": "validate", "valid": True, "validation_scope": "static",
        "schema_ver": service.snapshot_hash,
        "columns": [{"name": "name", "type": "string"}], "effective_limit": 2,
    }


@pytest.mark.parametrize("mode", ["execute", "validate"])
def test_snapshot_precondition_precedes_compilation(service, monkeypatch, mode):
    def forbidden(*args, **kwargs):
        pytest.fail("stale catalog must reject before compilation")

    monkeypatch.setattr(service, "_compile_modeled_sql", forbidden)
    with pytest.raises(OdaError) as error:
        service.query("invalid SQL", mode=mode, expected_schema_ver="old")
    assert error.value.code == "schema_version_mismatch"
    assert error.value.details["failure_stage"] == "schema_precondition"
    assert error.value.details["repair_class"] == "schema_mapping_required"


def test_both_query_modes_share_semantic_diagnostics(service):
    errors = []
    for mode in ("execute", "validate"):
        with pytest.raises(OdaError) as error:
            service.query("SELECT c.name FROM Customer AS c", mode=mode)
        errors.append((error.value.code, error.value.message, error.value.details))
    assert errors[0] == errors[1]
    assert errors[0][2]["failure_stage"] == "semantic_validation"


def test_invalid_mode_rejects_before_compilation(service, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid mode must not compile")

    monkeypatch.setattr(service, "_compile_modeled_sql", forbidden)
    with pytest.raises(OdaError, match="mode"):
        service.query("SELECT c.name AS name FROM Customer AS c", mode="anything")


@pytest.mark.parametrize("include_refs", [False, True])
def test_empty_results_preserve_compiled_columns(service, include_refs):
    result = service.query(
        "SELECT c.customer_id AS id, c.name AS name FROM Customer AS c WHERE c.customer_id < 0",
        include_refs=include_refs, expected_schema_ver=service.snapshot_hash,
    )
    assert result["items"] == []
    assert result["metadata"] == {
        "schema_ver": service.snapshot_hash,
        "columns": [{"name": "id", "type": "int"}, {"name": "name", "type": "string"}],
        "effective_limit": 100, "truncation_reasons": [],
        "reference_level": "row" if include_refs else "none",
    }


@pytest.mark.parametrize("mode", ["execute", "validate"])
def test_inspected_model_version_can_pin_query(service, mode):
    inspection = service.expand("Customer")
    result = service.query(
        "SELECT c.name AS name FROM Customer AS c", mode=mode,
        expected_schema_ver=inspection["schema_ver"],
    )
    assert inspection["schema_ver"] == service.snapshot_hash
    if mode == "validate":
        assert result["schema_ver"] == inspection["schema_ver"]
    else:
        assert result["metadata"]["schema_ver"] == inspection["schema_ver"]


def test_query_metadata_explains_limits_and_reference_grain(service):
    result = service.query("SELECT c.name AS name FROM Customer AS c LIMIT 0", include_refs=True)
    assert result["metadata"]["effective_limit"] == 0
    assert result["metadata"]["truncation_reasons"] == ["row_limit"]
    assert result["truncated"] is True
    aggregate = service.query("SELECT COUNT(*) AS n FROM Customer AS c", include_refs=True)
    assert aggregate["metadata"]["columns"] == [{"name": "n", "type": "int"}]
    assert aggregate["metadata"]["reference_level"] == "query"


def test_transports_share_validation_envelope_and_mcp_output_schema(service, monkeypatch):
    import asyncio
    from fastapi.testclient import TestClient
    from oda.agent.tool_runner import _run_tool
    from oda.runtime.tenants import TenantRegistry
    from oda.transport.mcp import create_mcp
    from oda.transport.rest.app import create_app
    from oda.transport.rest.contracts import render_tool_contracts_json

    def forbidden(*args, **kwargs):
        pytest.fail("transport validation must not access the database")

    monkeypatch.setattr(service._engine, "connect", forbidden)
    registry = TenantRegistry()
    registry.register_service("key", service)
    client = TestClient(create_app(registry))
    mcp = create_mcp(service)
    for sql, schema_ver in (
        ("SELECT c.name AS name FROM Customer AS c", service.snapshot_hash),
        ("SELECT c.name FROM Customer AS c", service.snapshot_hash),
        ("invalid SQL", "outdated-version"),
    ):
        arguments = {"sql": sql, "mode": "validate", "expected_schema_ver": schema_ver}
        rest = client.post("/tools/query_abox", json=arguments, headers={"Authorization": "Bearer key"}).json()
        demo = _run_tool(service, "query_abox", arguments)
        result = asyncio.run(mcp.call_tool("query_abox", arguments))
        assert isinstance(result, tuple), "MCP query must provide structured output"
        assert rest == demo == result[1] == json.loads(result[0][0].text)
    tool = next(t for t in asyncio.run(mcp.list_tools()) if t.name == "query_abox")
    contract = next(t for t in json.loads(render_tool_contracts_json())["tools"] if t["name"] == "query_abox")
    assert tool.outputSchema == contract["output_schema"]
    assert tool.outputSchema["type"] == "object"
    assert "QueryValidationResult" in tool.outputSchema["$defs"]


def test_result_metadata_exposes_byte_truncation(service, monkeypatch):
    config = service._config.model_copy(update={
        "query": service._config.query.model_copy(update={"max_response_bytes": 30}),
    })
    monkeypatch.setattr(service, "_config", config)
    result = service.query("SELECT c.name AS name FROM Customer AS c")
    assert result["items"] == []
    assert result["truncated"] is True
    assert result["metadata"]["columns"] == [{"name": "name", "type": "string"}]
    assert result["metadata"]["truncation_reasons"] == ["response_bytes"]


@pytest.fixture(scope="module")
def service() -> OdaService:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(
            sa.text("CREATE TABLE invoice (invoice_id INTEGER PRIMARY KEY, customer_id INTEGER, total NUMERIC)")
        )
        connection.execute(sa.text("INSERT INTO customer (customer_id, name) VALUES (1, 'Ada')"))
        connection.execute(
            sa.text("INSERT INTO invoice (invoice_id, customer_id, total) VALUES (10, 1, 12.50)")
        )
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
                    "links": {
                        "invoices": {
                            "target": "Invoice",
                            "cardinality": "1:N",
                            "inverse": "customer",
                            "description": "Customer invoices.",
                            "source": {"via": "customer_id"},
                        }
                    },
                },
                "Invoice": {
                    "description": "An invoice.",
                    "source": "invoice",
                    "key": {"parts": ["invoice_id"]},
                    "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "total": {"type": "decimal", "description": "Total."},
                    },
                    "links": {
                        "customer": {
                            "target": "Customer",
                            "cardinality": "N:1",
                            "inverse": "invoices",
                            "description": "Billed customer.",
                            "source": {"via": "customer_id"},
                        }
                    },
                },
            },
        }
    )
    return OdaService(tbox, engine)


def test_service_returns_query_ref_for_aggregate(service: OdaService) -> None:
    """Removing service-owned validation must not permit aggregate execution."""
    result = service.query(
        "SELECT SUM(i.total) AS revenue FROM Invoice AS i",
        {},
        include_refs=True,
    )

    assert result["items"][0]["revenue"] > 0
    assert result["ref"]["schema_ver"] == service.snapshot_hash
    assert "next_cursor" not in result


def test_public_service_rejects_legacy_internal_link_vocabulary(service: OdaService) -> None:
    """Only compiler-owned exploration may use generated keys or bridge Models."""
    with pytest.raises(OdaError) as key_error:
        service.query("SELECT i.__oda_invoice_id AS id FROM Invoice AS i", {})
    assert key_error.value.details["repair_class"] == "internal_key_restricted"

    with pytest.raises(OdaError) as bridge_error:
        service.query("SELECT b.__oda_bridge_source_id AS id FROM __oda_bridge_x AS b", {})
    assert bridge_error.value.details["repair_class"] == "internal_key_restricted"


def test_expand_exposes_tbox_not_physical_mapping(service: OdaService) -> None:
    """Changing a T-Box source mapping must not disclose it to SQL authors."""
    model = service.expand("Invoice")["concept"]

    assert "customer" in model["links"]
    assert model["properties"]["total"]["type"] == "decimal"
    assert "modeled_sql" not in model
    assert "chinook" not in json.dumps(model).lower()


def test_service_fingerprints_canonical_validated_parameter_values(service: OdaService) -> None:
    """Equivalent typed binds have one stable answer-attribution fingerprint."""
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_id >= :first_id"

    from_string = service.query(sql, {"first_id": "10"}, digest=False, include_refs=True)
    from_integer = service.query(sql, {"first_id": 10}, digest=False, include_refs=True)

    assert from_string["items"] == from_integer["items"]
    assert from_string["items"][0]["ref"]["fingerprint"] == from_integer["items"][0]["ref"]["fingerprint"]


def test_service_listener_receives_only_modeled_and_trusted_physical_sql(
    service: OdaService,
) -> None:
    """A listener observes the compiled path, never a caller SQL payload."""
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))

    service.query("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", {})

    event = dict(events)["query_abox"]
    assert event["modeled_sql"].startswith("SELECT")
    assert '"invoice"' in event["physical_sql"]
    assert "dsl" not in event
