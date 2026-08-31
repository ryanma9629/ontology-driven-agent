"""Modeled SQL integration coverage for the transport-agnostic service."""

from __future__ import annotations

import json

import pytest
import sqlalchemy as sa

from oda.application.service import OdaService
from oda.errors import OdaError
from oda.tbox.loader import parse_tbox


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
    assert key_error.value.details == {"repair_class": "internal_key_restricted"}

    with pytest.raises(OdaError) as bridge_error:
        service.query("SELECT b.__oda_bridge_source_id AS id FROM __oda_bridge_x AS b", {})
    assert bridge_error.value.details == {"repair_class": "internal_key_restricted"}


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
