"""Exploration operations execute fixed queries through semantic Models."""

from __future__ import annotations

from decimal import Decimal

import sqlalchemy as sa

from oda.application.service import OdaService
from oda.tbox.loader import parse_tbox


def _service() -> OdaService:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(
            sa.text("CREATE TABLE invoice (invoice_id INTEGER PRIMARY KEY, customer_id INTEGER, total NUMERIC)")
        )
        connection.execute(sa.text("INSERT INTO customer (customer_id, name) VALUES (1, 'Ada')"))
        connection.execute(
            sa.text("INSERT INTO invoice (invoice_id, customer_id, total) VALUES (10, 1, 12.50), (11, 1, 8.00)")
        )
    tbox = parse_tbox(
        {
            "version": 3,
            "object_types": {
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["customer_id"]}, "title": "name",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                        "name": {"type": "string", "description": "Name."},
                    },
                    "links": {"invoices": {
                        "target": "Invoice", "cardinality": "1:N", "inverse": "customer",
                        "description": "Customer invoices.", "source": {"via": "customer_id"},
                    }},
                },
                "Invoice": {
                    "description": "An invoice.", "source": "invoice",
                    "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "total": {"type": "decimal", "description": "Total."},
                    },
                    "links": {"customer": {
                        "target": "Customer", "cardinality": "N:1", "inverse": "invoices",
                        "description": "Billed customer.", "source": {"via": "customer_id"},
                    }},
                },
            },
        }
    )
    return OdaService(tbox, engine)


def test_sample_projects_only_public_modeled_columns() -> None:
    """A sample must not bypass the catalog or expose generated key bindings."""
    result = _service().sample("Invoice", 2)

    assert result["items"] == [
        {"invoice_id": 10, "total": Decimal("12.5000000000")},
        {"invoice_id": 11, "total": Decimal("8.0000000000")},
    ]
    assert all(not key.startswith("__oda_") for key in result["items"][0])


def test_stats_and_link_values_execute_as_modeled_sql() -> None:
    """Removing catalog navigation must break both aggregate and link exploration."""
    service = _service()

    stats = service.profile_property_stats("Invoice", "total")
    values = service.profile_property_values("Invoice", "customer.name")

    assert stats["rows"] == 2
    assert stats["distinct"] == 2
    assert values["values"] == [{"value": "Ada", "count": 2}]
