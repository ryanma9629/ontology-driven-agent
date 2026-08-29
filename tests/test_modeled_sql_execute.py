"""Bounded execution tests for generated Modeled SQL physical queries."""

from __future__ import annotations

import sqlalchemy as sa
import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.execute import execute_modeled_sql
from oda.errors import OdaError
from oda.runtime.config import QueryConfig
from oda.tbox.loader import parse_tbox


@pytest.fixture()
def catalog():
    return compile_semantic_catalog(
        parse_tbox(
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
        ),
        "execute-test",
    )


@pytest.fixture()
def engine():
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(
            sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, country TEXT NOT NULL)")
        )
        connection.execute(
            sa.text(
                "INSERT INTO customer (customer_id, country) VALUES "
                "(1, 'US'), (2, 'CA'), (3, 'GB')"
            )
        )
    yield engine
    engine.dispose()


@pytest.fixture()
def query_config() -> QueryConfig:
    return QueryConfig(max_rows=2, max_offset=20, max_response_bytes=1024)


def test_executor_returns_flat_explicit_aliases_and_exact_limit(engine, catalog, query_config) -> None:
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id LIMIT 2",
        {},
        catalog,
        engine,
        query_config,
    )

    assert result.items == [{"country": "US"}, {"country": "CA"}]
    assert list(result.items[0]) == ["country"]
    assert result.truncated is True
    assert result.truncation_reasons == ("row_limit",)
    assert all("__oda" not in key for item in result.items for key in item)


def test_executor_preserves_an_explicit_zero_limit(engine, catalog, query_config) -> None:
    """A zero row budget must not be widened by the physical truncation probe."""
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id LIMIT 0",
        {},
        catalog,
        engine,
        query_config,
    )

    assert result.items == []
    assert result.truncated is True
    assert result.truncation_reasons == ("row_limit",)


def test_executor_preserves_a_one_row_limit(engine, catalog, query_config) -> None:
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id LIMIT 1",
        {},
        catalog,
        engine,
        query_config,
    )

    assert result.items == [{"country": "US"}]
    assert result.truncation_reasons == ("row_limit",)


def test_executor_distinguishes_an_exact_limit_from_the_default_row_cap(engine, catalog) -> None:
    exact = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id LIMIT 3",
        {},
        catalog,
        engine,
        QueryConfig(max_rows=3, max_offset=20, max_response_bytes=1024),
    )
    capped = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id",
        {},
        catalog,
        engine,
        QueryConfig(max_rows=2, max_offset=20, max_response_bytes=1024),
    )

    assert exact.items == [{"country": "US"}, {"country": "CA"}, {"country": "GB"}]
    assert exact.truncated is False
    assert capped.items == [{"country": "US"}, {"country": "CA"}]
    assert capped.truncation_reasons == ("row_limit",)


def test_executor_preserves_distinct_result_grain(engine, catalog, query_config) -> None:
    """Hidden row keys must not make duplicate visible values reappear under DISTINCT."""
    with engine.begin() as connection:
        connection.execute(sa.text("INSERT INTO customer (customer_id, country) VALUES (4, 'US')"))

    result = execute_modeled_sql(
        "SELECT DISTINCT c.country AS country FROM Customer AS c ORDER BY c.country",
        {},
        catalog,
        engine,
        QueryConfig(max_rows=10, max_offset=20, max_response_bytes=1024),
    )

    assert result.items == [{"country": "CA"}, {"country": "GB"}, {"country": "US"}]
    assert result.keys is None


def test_executor_binds_only_validated_named_parameters(engine, catalog, query_config) -> None:
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c "
        "WHERE c.customer_id >= :first_id ORDER BY c.customer_id",
        {"first_id": 2},
        catalog,
        engine,
        query_config,
    )

    assert result.items == [{"country": "CA"}, {"country": "GB"}]
    assert result.truncated is False


def test_executor_enforces_response_byte_budget(engine, catalog) -> None:
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id",
        {},
        catalog,
        engine,
        QueryConfig(max_rows=3, max_response_bytes=20),
    )

    assert result.items == [{"country": "US"}]
    assert result.truncated is True
    assert result.truncation_reasons == ("response_bytes",)


def test_executor_hides_physical_identifiers_in_execution_errors(catalog, query_config) -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    try:
        with pytest.raises(OdaError) as raised:
            execute_modeled_sql(
                "SELECT c.country AS country FROM Customer AS c",
                {},
                catalog,
                engine,
                query_config,
            )
    finally:
        engine.dispose()

    assert "customer" not in raised.value.message.lower()
    assert "customer" not in (raised.value.hint or "").lower()
