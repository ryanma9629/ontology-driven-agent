"""Tests for the constrained, semantic Modeled SQL read profile."""

from __future__ import annotations

import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
from oda.errors import OdaError
from oda.runtime.config import QueryConfig
from oda.tbox.loader import parse_tbox


@pytest.fixture()
def catalog():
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
                },
                "Invoice": {
                    "description": "An invoice.",
                    "source": "invoice",
                    "key": {"parts": ["invoice_id"]},
                    "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "invoice_date": {"type": "date", "description": "Invoice date."},
                        "total": {"type": "float", "description": "Invoice total."},
                        "customer_key": {
                            "type": "int",
                            "visibility": "internal",
                            "source": "customer_id",
                            "description": "Internal relationship key.",
                        },
                    },
                    "links": {
                        "customer": {
                            "target": "Customer",
                            "description": "Billed customer.",
                            "multiplicity": {
                                "targets_per_source": "zero_or_one",
                                "sources_per_target": "zero_or_many",
                            },
                            "inverse": {"name": "invoices", "description": "Customer invoices."},
                            "binding": {
                                "direct": {
                                    "pairs": [
                                        {
                                            "source_property": "customer_key",
                                            "target_property": "customer_id",
                                        }
                                    ]
                                }
                            },
                        }
                    },
                },
            },
        }
    )
    return compile_semantic_catalog(tbox, "snapshot")


@pytest.fixture()
def query_config() -> QueryConfig:
    return QueryConfig(max_rows=20, max_offset=50)


def test_accepts_explicit_aliases_and_typed_parameters(catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE i.invoice_date >= :from_date LIMIT 20",
        {"from_date": "2026-01-01"},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_id",)
    assert query.parameter_types == {"from_date": "date"}
    assert query.outer_limit == 20
    assert query.model_aliases == {"i": "Invoice"}


def test_accepts_cte_scope_and_standard_expression(catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "WITH totals AS ("
        "SELECT i.invoice_id AS invoice_id, CAST(i.total AS DECIMAL) AS total "
        "FROM Invoice AS i WHERE i.total > :minimum"
        ") SELECT t.invoice_id AS invoice_id, CASE WHEN t.total > 10 THEN 'high' ELSE 'low' END AS band "
        "FROM totals AS t ORDER BY band LIMIT 10",
        {"minimum": 3.5},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_id", "band")
    assert query.model_aliases == {"i": "Invoice"}


def test_accepts_allowlisted_aggregate_scalar_and_window_nodes(catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "SELECT ABS(i.total) AS absolute_total, AVG(i.total) AS average_total, UPPER('row') AS upper_label, "
        "ROW_NUMBER() OVER (ORDER BY i.invoice_date) AS row_number "
        "FROM Invoice AS i LIMIT 10",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("absolute_total", "average_total", "upper_label", "row_number")


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM Invoice AS i",
        "SELECT i.invoice_id AS invoice_id FROM chinook.invoice AS i",
        "DELETE FROM Invoice",
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i; SELECT 1",
        "SELECT i.__oda_customer_key AS customer_key FROM Invoice AS i",
        "SELECT Invoice.invoice_id AS invoice_id FROM Invoice",
        "SELECT invoice_id AS invoice_id FROM Invoice AS i",
        "SELECT i.invoice_id FROM Invoice AS i",
        "SELECT i.invoice_id AS duplicate, i.total AS duplicate FROM Invoice AS i",
    ],
)
def test_rejects_non_profile_sql(sql, catalog, query_config) -> None:
    with pytest.raises(OdaError, match="Modeled SQL"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


@pytest.mark.parametrize(
    ("sql", "parameters", "message"),
    [
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_date >= :from_date LIMIT 1",
            {},
            "missing parameter",
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
            {"unused": 1},
            "unknown parameter",
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_date >= :from_date LIMIT 1",
            {"from_date": 3},
            "invalid value",
        ),
    ],
)
def test_rejects_invalid_parameter_bindings(sql, parameters, message, catalog, query_config) -> None:
    with pytest.raises(OdaError, match=message) as error:
        parse_and_validate_modeled_sql(sql, parameters, catalog, query_config)

    assert error.value.hint


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 21", "max_rows"),
        ("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1 OFFSET 51", "max_offset"),
        ("SELECT i.missing AS missing FROM Invoice AS i LIMIT 1", "unknown property"),
        ("SELECT i.invoice_id AS invoice_id FROM unknown_table AS i LIMIT 1", "unknown semantic Model"),
    ],
)
def test_rejects_out_of_profile_limits_and_semantic_names(sql, message, catalog, query_config) -> None:
    with pytest.raises(OdaError, match=message) as error:
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)

    assert error.value.hint
