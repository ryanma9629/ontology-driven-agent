"""PostgreSQL is the first subject of the reusable A-Box backend suite."""

from __future__ import annotations

import sqlalchemy as sa

from oda.abox.backends.relational import PostgresABoxBackend
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.runtime.config import QueryConfig
from oda.tbox.loader import parse_tbox

from .backend_conformance import (
    assert_bounded_parameterized_read_contract,
    assert_response_budget_contract,
)


def test_postgres_backend_satisfies_bounded_parameterized_read_contract() -> None:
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
            connection.execute(
                sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, country TEXT NOT NULL)")
            )
            connection.execute(
                sa.text("INSERT INTO customer VALUES (1, 'US'), (2, 'US'), (3, 'US'), (4, 'CA')")
            )

        assert_bounded_parameterized_read_contract(
            PostgresABoxBackend(engine),
            compile_semantic_catalog(tbox, "backend-conformance"),
            QueryConfig(max_rows=2, max_offset=20, max_response_bytes=1024),
        )
    finally:
        engine.dispose()


def test_postgres_backend_satisfies_response_budget_contract() -> None:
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
            connection.execute(
                sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, country TEXT NOT NULL)")
            )
            connection.execute(sa.text("INSERT INTO customer VALUES (1, 'US'), (2, 'US'), (3, 'US')"))

        assert_response_budget_contract(
            PostgresABoxBackend(engine),
            compile_semantic_catalog(tbox, "backend-response-budget"),
        )
    finally:
        engine.dispose()
