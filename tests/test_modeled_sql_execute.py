"""Bounded execution tests for generated Modeled SQL physical queries."""

from __future__ import annotations

import json

import sqlalchemy as sa
import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.execute import ModeledSqlExecutor, execute_modeled_sql
from oda.abox.modeled_sql.rewrite import PhysicalOutputColumn, PhysicalQuery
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


def test_executor_runs_count_star(engine, catalog, query_config) -> None:
    """COUNT(*) is a portable row aggregate, not a wildcard projection."""
    result = execute_modeled_sql(
        "SELECT COUNT(*) AS customer_count FROM Customer AS c",
        {},
        catalog,
        engine,
        query_config,
    )

    assert result.items == [{"customer_count": 3}]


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


@pytest.mark.parametrize(
    ("sql", "expected_items", "expected_keys"),
    [
        (
            "SELECT C.Country AS Country FROM Customer AS C ORDER BY Country",
            [{"country": "CA"}, {"country": "GB"}],
            [2, 3],
        ),
        (
            'SELECT c.country AS "Country" FROM Customer AS c ORDER BY c.customer_id',
            [{"Country": "US"}, {"Country": "CA"}],
            [1, 2],
        ),
        (
            "SELECT DISTINCT c.customer_id AS Customer_ID FROM Customer AS c ORDER BY c.customer_id",
            [{"customer_id": 1}, {"customer_id": 2}],
            [1, 2],
        ),
    ],
)
def test_executor_preserves_sql_alias_case_semantics_through_result_shaping(
    engine, catalog, query_config, sql, expected_items, expected_keys
) -> None:
    """Quote-rendering an unquoted alias must not make it case-sensitive."""
    result = execute_modeled_sql(sql, {}, catalog, engine, query_config)

    assert result.items == expected_items
    assert result.keys == expected_keys


def test_executor_sanitizes_result_shaping_errors(engine, query_config) -> None:
    """A physical result-key mismatch must not expose a SQLAlchemy exception."""
    physical = PhysicalQuery(
        sql="SELECT 'US' AS country",
        output_columns=(PhysicalOutputColumn("missing"),),
        effective_limit=1,
    )

    with pytest.raises(OdaError) as raised:
        ModeledSqlExecutor(engine).execute(physical, {}, query_config)

    assert raised.value.code == "query_execution_error"
    assert "missing" not in raised.value.message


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


def test_executor_uses_the_validator_canonical_parameter_values(engine, catalog, query_config) -> None:
    """Pydantic-coerced semantic inputs must be the values actually sent to SQLAlchemy."""
    seen_parameters: list[object] = []

    def capture_bind(_connection, _cursor, _statement, parameters, _context, _executemany) -> None:
        seen_parameters.append(parameters)

    sa.event.listen(engine, "before_cursor_execute", capture_bind)
    try:
        result = execute_modeled_sql(
            "SELECT c.country AS country FROM Customer AS c "
            "WHERE c.customer_id >= :first_id ORDER BY c.customer_id",
            {"first_id": "2"},
            catalog,
            engine,
            query_config,
        )
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_bind)

    assert result.items == [{"country": "CA"}, {"country": "GB"}]
    assert any(2 in values for values in seen_parameters if isinstance(values, tuple))


def test_executor_rejects_boolean_for_an_integer_parameter(engine, catalog, query_config) -> None:
    """Python bool is not an interchangeable semantic integer bind value."""
    with pytest.raises(OdaError, match="invalid value"):
        execute_modeled_sql(
            "SELECT c.country AS country FROM Customer AS c WHERE c.customer_id >= :first_id",
            {"first_id": True},
            catalog,
            engine,
            query_config,
        )


def test_executor_enforces_response_byte_budget(engine, catalog) -> None:
    result = execute_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id",
        {},
        catalog,
        engine,
        QueryConfig(max_rows=3, max_response_bytes=40),
    )

    assert result.items == [{"country": "US"}]
    assert result.truncated is True
    assert result.truncation_reasons == ("response_bytes",)


@pytest.mark.parametrize(
    ("physical", "minimum_payload", "below_minimum"),
    [
        (
            PhysicalQuery(
                sql="SELECT 'US' AS country WHERE 0",
                output_columns=(PhysicalOutputColumn("country"),),
                effective_limit=1,
            ),
            {"items": [], "keys": None},
            23,
        ),
        (
            PhysicalQuery(
                sql="SELECT 'US' AS country, 1 AS __oda_ref_0 WHERE 0",
                output_columns=(PhysicalOutputColumn("country"),),
                effective_limit=1,
                key_columns=("__oda_ref_0",),
            ),
            {"items": [], "keys": []},
            21,
        ),
        (
            PhysicalQuery(
                sql="SELECT 'US' AS country, 1 AS __oda_ref_0, 2 AS __oda_ref_1 WHERE 0",
                output_columns=(PhysicalOutputColumn("country"),),
                effective_limit=1,
                key_columns=("__oda_ref_0", "__oda_ref_1"),
            ),
            {"items": [], "keys": []},
            21,
        ),
    ],
)
def test_executor_fails_closed_when_even_its_empty_response_exceeds_the_byte_budget(
    engine, physical, minimum_payload, below_minimum
) -> None:
    """A configured cap must never claim an oversized empty result is within budget."""
    minimum_bytes = len(
        json.dumps(minimum_payload, ensure_ascii=False, separators=(",", ":")).encode()
    )

    at_minimum = ModeledSqlExecutor(engine).execute(
        physical,
        {},
        QueryConfig(max_rows=1, max_response_bytes=minimum_bytes),
    )
    assert {"items": at_minimum.items, "keys": at_minimum.keys} == minimum_payload

    with pytest.raises(OdaError) as raised:
        ModeledSqlExecutor(engine).execute(
            physical,
            {},
            QueryConfig(max_rows=1, max_response_bytes=below_minimum),
        )

    assert raised.value.code == "query_execution_error"
    assert "budget" in raised.value.message.lower()
    assert "country" not in raised.value.message.lower()


@pytest.mark.parametrize(
    ("sql", "parameters", "key_columns"),
    [
        (
            'SELECT :country AS country, :first_key AS "__oda_ref_0"',
            {"country": "US", "first_key": "x" * 500},
            ("__oda_ref_0",),
        ),
        (
            'SELECT :country AS country, :first_key AS "__oda_ref_0", :second_key AS "__oda_ref_1"',
            {"country": "US", "first_key": "x" * 500, "second_key": "y" * 500},
            ("__oda_ref_0", "__oda_ref_1"),
        ),
    ],
)
def test_executor_counts_scalar_and_composite_row_keys_inside_the_response_byte_budget(
    engine, sql, parameters, key_columns
) -> None:
    """Truncating items without their nested row keys would exceed the advertised cap."""
    physical = PhysicalQuery(
        sql=sql,
        output_columns=(PhysicalOutputColumn("country"),),
        effective_limit=1,
        key_columns=key_columns,
    )

    result = ModeledSqlExecutor(engine).execute(
        physical,
        parameters,
        QueryConfig(max_rows=1, max_response_bytes=100),
    )

    encoded = json.dumps({"items": result.items, "keys": result.keys}, ensure_ascii=False, separators=(",", ":")).encode()
    assert len(encoded) <= 100
    assert result.items == []
    assert result.keys == []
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


@pytest.mark.parametrize(
    ("sqlstate", "expected_code"),
    [
        ("42P01", "schema_drift"),
        ("57014", "timeout"),
        ("22012", "db_error"),
    ],
)
def test_executor_preserves_safe_sqlstate_classification(sqlstate, expected_code, query_config) -> None:
    """Transport callers need canonical database codes without generated SQL."""
    physical_token = "physical_secret_table__do_not_publish"

    class DriverFailure(Exception):
        def __init__(self, state: str) -> None:
            self.sqlstate = state

    class FailingEngine:
        def connect(self):
            raise sa.exc.OperationalError(
                f"SELECT * FROM {physical_token}",
                {},
                DriverFailure(sqlstate),
            )

    physical = PhysicalQuery(
        sql=f"SELECT * FROM {physical_token}",
        output_columns=(PhysicalOutputColumn("value"),),
        effective_limit=1,
    )

    with pytest.raises(OdaError) as raised:
        ModeledSqlExecutor(FailingEngine()).execute(physical, {}, query_config)

    assert raised.value.code == expected_code
    assert physical_token not in raised.value.message
    assert physical_token not in (raised.value.hint or "")
    assert raised.value.details == {
        "failure_stage": "physical_execution",
        "repair_class": (
            "schema_mapping_required" if expected_code == "schema_drift"
            else "narrow_query_required" if expected_code == "timeout"
            else "physical_execution_failed"
        ),
        "sqlstate": sqlstate,
    }
