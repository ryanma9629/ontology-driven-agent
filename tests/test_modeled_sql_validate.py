"""Tests for the constrained, semantic Modeled SQL read profile."""

from __future__ import annotations

import pytest
from sqlglot import exp

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.profile import validate_read_profile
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
    assert query.model_aliases == {"scope_0.i": "Invoice"}


def test_validation_errors_expose_safe_repair_classes(catalog, query_config) -> None:
    """Agents can repair query shape without parsing unstable error prose."""
    with pytest.raises(OdaError) as alias_error:
        parse_and_validate_modeled_sql("SELECT i.invoice_id FROM Invoice AS i", {}, catalog, query_config)
    assert alias_error.value.details == {"repair_class": "projection_alias_required"}

    with pytest.raises(OdaError) as property_error:
        parse_and_validate_modeled_sql("SELECT i.nope AS nope FROM Invoice AS i", {}, catalog, query_config)
    assert property_error.value.details == {"repair_class": "public_property_required"}

    with pytest.raises(OdaError) as join_error:
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "CROSS JOIN Customer AS c ON i.customer = c",
            {},
            catalog,
            query_config,
        )
    assert join_error.value.details == {"repair_class": "relationship_join_kind_required"}


@pytest.mark.parametrize(
    ("sql", "parameters", "repair_class"),
    [
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_date >= :from_date",
            {},
            "parameter_binding_required",
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_date > 10",
            {},
            "semantic_type_alignment_required",
        ),
        (
            "SELECT i.invoice_date AS invoice_date, SUM(i.total) AS total "
            "FROM Invoice AS i GROUP BY i.invoice_id",
            {},
            "grouping_expression_required",
        ),
        (
            "SELECT i.invoice_id || 'x' AS invoice_label FROM Invoice AS i",
            {},
            "portable_expression_required",
        ),
    ],
)
def test_common_authoring_failures_use_bounded_repair_classes(
    sql, parameters, repair_class, catalog, query_config
) -> None:
    """Families of recurring errors must not force the Agent to parse prose."""
    with pytest.raises(OdaError) as validation_error:
        parse_and_validate_modeled_sql(sql, parameters, catalog, query_config)

    assert validation_error.value.details == {"repair_class": repair_class}


def test_relation_alias_failure_has_a_dedicated_repair_class(catalog, query_config) -> None:
    """A missing Model/CTE alias needs a different repair from a SELECT alias."""
    with pytest.raises(OdaError) as relation_error:
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice",
            {},
            catalog,
            query_config,
        )

    assert relation_error.value.details == {"repair_class": "relation_alias_required"}


def test_parseable_query_batches_independent_authoring_diagnostics(catalog, query_config) -> None:
    """One validation failure can report the other deterministic edits too."""
    with pytest.raises(OdaError) as validation_error:
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id, i.total FROM Invoice",
            {},
            catalog,
            query_config,
        )

    assert validation_error.value.details == {
        "repair_class": "projection_alias_required",
        "diagnostics": [
            {
                "repair_class": "relation_alias_required",
                "message": "Every Model or CTE requires an explicit AS alias.",
                "hint": "Give every Model and CTE an explicit AS alias.",
            },
            {
                "repair_class": "projection_alias_required",
                "message": "Every SELECT projection requires an explicit AS alias.",
                "hint": "Give every SELECT projection an explicit AS output_label.",
            },
            {
                "repair_class": "projection_alias_required",
                "message": "Every SELECT projection requires an explicit AS alias.",
                "hint": "Give every SELECT projection an explicit AS output_label.",
            },
        ],
    }


def test_parseable_wildcard_reports_a_batch_diagnostic(catalog, query_config) -> None:
    """A wildcard and a missing relation alias are independent mechanical edits."""
    with pytest.raises(OdaError) as validation_error:
        parse_and_validate_modeled_sql("SELECT * FROM Invoice", {}, catalog, query_config)

    assert validation_error.value.details == {
        "repair_class": "wildcard_projection_unsupported",
        "diagnostics": [
            {
                "repair_class": "relation_alias_required",
                "message": "Every Model or CTE requires an explicit AS alias.",
                "hint": "Give every Model and CTE an explicit AS alias.",
            },
            {
                "repair_class": "wildcard_projection_unsupported",
                "message": "SELECT * is not supported by Modeled SQL.",
                "hint": "List each needed public Property explicitly.",
            },
        ],
    }


def test_batch_diagnostics_exclude_the_conventional_exists_select_one(catalog, query_config) -> None:
    """EXISTS SELECT 1 is internally labelled and is not an authoring defect."""
    with pytest.raises(OdaError) as validation_error:
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id FROM Invoice "
            "WHERE EXISTS (SELECT 1 FROM Customer AS c WHERE i.customer = c)",
            {},
            catalog,
            query_config,
        )

    assert validation_error.value.details == {
        "repair_class": "projection_alias_required",
        "diagnostics": [
            {
                "repair_class": "relation_alias_required",
                "message": "Every Model or CTE requires an explicit AS alias.",
                "hint": "Give every Model and CTE an explicit AS alias.",
            },
            {
                "repair_class": "projection_alias_required",
                "message": "Every SELECT projection requires an explicit AS alias.",
                "hint": "Give every SELECT projection an explicit AS output_label.",
            },
        ],
    }


def test_fanout_and_missing_semantic_from_failures_have_repair_classes(catalog, query_config) -> None:
    """Aggregation cardinality and scalar query shape need deterministic repairs."""
    with pytest.raises(OdaError) as fanout_error:
        parse_and_validate_modeled_sql(
            "SELECT SUM(c.customer_id) AS customer_total FROM Customer AS c "
            "JOIN Invoice AS i ON i.customer = c",
            {},
            catalog,
            query_config,
        )
    assert fanout_error.value.details == {
        "repair_class": "fanout_aggregate_requires_preaggregation"
    }

    with pytest.raises(OdaError) as from_error:
        parse_and_validate_modeled_sql(
            "WITH invoices AS (SELECT i.invoice_id AS invoice_id FROM Invoice AS i) "
            "SELECT COUNT(*) AS invoice_count",
            {},
            catalog,
            query_config,
        )
    assert from_error.value.details == {"repair_class": "semantic_from_required"}


def test_canonical_link_repair_hint_uses_public_modeled_sql_syntax(catalog, query_config) -> None:
    """A failed relationship predicate must not instruct callers to use hidden keys."""
    with pytest.raises(OdaError) as join_error:
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "JOIN Customer AS c ON i.invoice_id = c.customer_id",
            {},
            catalog,
            query_config,
        )

    assert join_error.value.details == {"repair_class": "canonical_link_required"}
    assert "i.customer = c" in (join_error.value.hint or "")
    assert "hidden-key" not in (join_error.value.hint or "")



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
    assert query.model_aliases == {"scope_1.i": "Invoice"}


def test_accepts_allowlisted_aggregate_scalar_and_window_nodes(catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "SELECT ABS(i.total) AS absolute_total, AVG(i.total) OVER () AS average_total, UPPER('row') AS upper_label, "
        "ROW_NUMBER() OVER (ORDER BY i.invoice_date) AS row_number "
        "FROM Invoice AS i LIMIT 10",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("absolute_total", "average_total", "upper_label", "row_number")


def test_accepts_numeric_arithmetic_inside_an_aggregate(catalog, query_config) -> None:
    """Revenue measures may multiply compatible numeric semantic properties."""
    query = parse_and_validate_modeled_sql(
        "SELECT SUM(i.total * 2) AS revenue FROM Invoice AS i",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("revenue",)


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "SELECT SUM(i.total) AS revenue FROM Invoice AS i WHERE SUM(i.total) > 0",
            "does not allow aggregate functions in WHERE",
        ),
        (
            "SELECT i.invoice_id AS id FROM Invoice AS i WHERE ROW_NUMBER() OVER () > 1",
            "does not allow window expressions in WHERE",
        ),
        (
            "SELECT ROW_NUMBER() AS rn FROM Invoice AS i",
            "requires an OVER clause",
        ),
        (
            "SELECT LAG(i.total) AS prior FROM Invoice AS i",
            "requires an OVER clause",
        ),
        (
            "SELECT SUM(AVG(i.total)) AS bad FROM Invoice AS i",
            "does not allow nested aggregate functions",
        ),
        (
            "SELECT ROW_NUMBER() OVER () AS rn FROM Invoice AS i GROUP BY ROW_NUMBER() OVER ()",
            "does not allow window expressions in GROUP BY",
        ),
        (
            "SELECT i.invoice_id AS id FROM Invoice AS i HAVING i.invoice_id > 0",
            "HAVING requires GROUP BY or an aggregate expression",
        ),
        (
            "SELECT SUM(i.total) AS revenue FROM Invoice AS i HAVING ROW_NUMBER() OVER () > 0",
            "does not allow window expressions in HAVING",
        ),
        (
            "SELECT COUNT(i.invoice_id, i.total) AS n FROM Invoice AS i",
            "COUNT requires exactly one argument",
        ),
        (
            "SELECT CAST(i.invoice_date AS DECIMAL) AS bad FROM Invoice AS i",
            "does not allow CAST from date to decimal",
        ),
    ],
)
def test_rejects_clause_invalid_portable_aggregate_window_and_cast_forms(
    sql, message, catalog, query_config
) -> None:
    """Removing clause-aware expression policy must reopen rejected SQL forms."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_accepts_standard_simple_case_expression(catalog, query_config) -> None:
    """Simple CASE compares its base expression to typed WHEN operands."""
    query = parse_and_validate_modeled_sql(
        "SELECT CASE i.invoice_id WHEN 1 THEN 10 ELSE 0 END AS bucket FROM Invoice AS i",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("bucket",)


def test_accepts_portable_grouped_having_and_window_order_by(catalog, query_config) -> None:
    """Clause restrictions retain the documented grouped and windowed controls."""
    grouped = parse_and_validate_modeled_sql(
        "SELECT c.country AS country, SUM(c.customer_id) AS customer_total "
        "FROM Customer AS c GROUP BY c.country HAVING SUM(c.customer_id) > 1",
        {},
        catalog,
        query_config,
    )
    window_ordered = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS id FROM Invoice AS i "
        "ORDER BY ROW_NUMBER() OVER (ORDER BY i.invoice_date)",
        {},
        catalog,
        query_config,
    )
    aggregate_having = parse_and_validate_modeled_sql(
        "SELECT SUM(i.total) AS revenue FROM Invoice AS i HAVING SUM(i.total) > 1",
        {},
        catalog,
        query_config,
    )

    assert grouped.output_labels == ("country", "customer_total")
    assert window_ordered.output_labels == ("id",)
    assert aggregate_having.output_labels == ("revenue",)


def test_rejects_aggregate_in_join_on_before_link_matching(catalog, query_config) -> None:
    """JOIN predicates cannot hide aggregate misuse behind canonical-Link errors."""
    with pytest.raises(OdaError, match="does not allow aggregate functions in JOIN ON"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS id FROM Invoice AS i "
            "JOIN Customer AS c ON SUM(i.__oda_customer_key) = c.__oda_customer_id",
            {},
            catalog,
            query_config,
        )


def test_rejects_simple_case_with_incompatible_when_type(catalog, query_config) -> None:
    """Simple CASE must retain the same compatibility checks as searched predicates."""
    with pytest.raises(OdaError, match="incompatible semantic types"):
        parse_and_validate_modeled_sql(
            "SELECT CASE i.invoice_id WHEN 'one' THEN 1 ELSE 0 END AS bucket FROM Invoice AS i",
            {},
            catalog,
            query_config,
        )


def test_rejects_window_nested_inside_an_aggregate(catalog, query_config) -> None:
    """A second evaluation stage must use a CTE instead of nested analytics."""
    with pytest.raises(OdaError, match="does not allow nested aggregate functions or window expressions"):
        parse_and_validate_modeled_sql(
            "SELECT SUM(ROW_NUMBER() OVER ()) AS bad FROM Invoice AS i",
            {},
            catalog,
            query_config,
        )


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.invoice_date > 10",
            "incompatible semantic types",
        ),
        (
            "SELECT SUM(i.invoice_date) AS bad FROM Invoice AS i",
            "requires numeric input",
        ),
        (
            "SELECT UPPER(i.total) AS bad FROM Invoice AS i",
            "requires string input",
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.total LIKE '1%'",
            "LIKE requires string input",
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.invoice_date BETWEEN 1 AND 2",
            "incompatible semantic types",
        ),
    ],
)
def test_rejects_incompatible_expression_operands(sql, message, catalog, query_config) -> None:
    """Removing semantic expression typing must let catalog-invalid SQL through."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_requires_grouping_for_nonaggregate_projection(catalog, query_config) -> None:
    """An aggregate cannot make an ungrouped semantic dimension portable."""
    with pytest.raises(OdaError, match="GROUP BY"):
        parse_and_validate_modeled_sql(
            "SELECT c.country AS country, SUM(c.customer_id) AS customer_total "
            "FROM Customer AS c",
            {},
            catalog,
            query_config,
        )


def test_accepts_compatible_expression_types_and_grouped_projection(catalog, query_config) -> None:
    """Numeric widening, explicit portable casts, and grouped dimensions remain usable."""
    query = parse_and_validate_modeled_sql(
        "SELECT c.country AS country, SUM(c.customer_id) AS customer_total "
        "FROM Customer AS c WHERE c.customer_id > 10 GROUP BY c.country",
        {},
        catalog,
        query_config,
    )
    cast_query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE i.invoice_date > CAST('2026-01-01' AS DATE)",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("country", "customer_total")
    assert cast_query.output_labels == ("invoice_id",)


def test_accepts_documented_substring_signature(catalog, query_config) -> None:
    """A profile allowlist omission must not make a documented text function unusable."""
    query = parse_and_validate_modeled_sql(
        "SELECT SUBSTRING(c.country FROM 1 FOR 2) AS country_prefix FROM Customer AS c",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("country_prefix",)


def test_accepts_portable_extract_with_typed_temporal_input(catalog, query_config) -> None:
    """EXTRACT is an ANSI-style typed expression, including in GROUP BY."""
    query = parse_and_validate_modeled_sql(
        "SELECT EXTRACT(YEAR FROM i.invoice_date) AS invoice_year, SUM(i.total) AS revenue "
        "FROM Invoice AS i GROUP BY EXTRACT(YEAR FROM i.invoice_date)",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_year", "revenue")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "SELECT EXTRACT(EPOCH FROM i.invoice_date) AS value FROM Invoice AS i",
            "does not allow EXTRACT field",
        ),
        (
            "SELECT EXTRACT(YEAR FROM i.total) AS value FROM Invoice AS i",
            "EXTRACT requires temporal input",
        ),
        (
            "SELECT EXTRACT(HOUR FROM i.invoice_date) AS value FROM Invoice AS i",
            "does not allow EXTRACT HOUR from date input",
        ),
    ],
)
def test_rejects_nonportable_or_type_invalid_extract_forms(sql, message, catalog, query_config) -> None:
    """EXTRACT stays portable and only accepts supported temporal parts."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_accepts_functions_wrapping_parameterized_portable_casts(catalog, query_config) -> None:
    """CAST type dimensions are not function calls in the source token stream."""
    query = parse_and_validate_modeled_sql(
        "SELECT ROUND(CAST(i.total AS DECIMAL(12, 2)), 1) AS rounded, "
        "LENGTH(CAST(c.country AS VARCHAR(20))) AS country_length "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.__oda_customer_key = c.__oda_customer_id",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("rounded", "country_length")


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "SELECT DISTINCT ON (i.invoice_id) i.invoice_id AS invoice_id FROM Invoice AS i",
            "DISTINCT ON",
        ),
        (
            "WITH recent AS MATERIALIZED (SELECT i.invoice_id AS invoice_id FROM Invoice AS i) "
            "SELECT r.invoice_id AS invoice_id FROM recent AS r",
            "MATERIALIZED",
        ),
        (
            "WITH recent AS NOT MATERIALIZED (SELECT i.invoice_id AS invoice_id FROM Invoice AS i) "
            "SELECT r.invoice_id AS invoice_id FROM recent AS r",
            "MATERIALIZED",
        ),
    ],
)
def test_rejects_postgres_only_distinct_and_cte_materialization(sql, message, catalog, query_config) -> None:
    """Portable Modeled SQL must not inherit PostgreSQL SELECT/CTE modifiers."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT ABS(i.total) AS result FROM Invoice AS i",
        "SELECT AVG(i.total) AS result FROM Invoice AS i",
        "SELECT CEIL(i.total) AS result FROM Invoice AS i",
        "SELECT CEILING(i.total) AS result FROM Invoice AS i",
        "SELECT CHAR_LENGTH(c.country) AS result FROM Customer AS c",
        "SELECT COALESCE(i.total, 0) AS result FROM Invoice AS i",
        "SELECT CONCAT(c.country, '!') AS result FROM Customer AS c",
        "SELECT COUNT(*) AS result FROM Invoice AS i",
        "SELECT COUNT(DISTINCT i.invoice_id) AS result FROM Invoice AS i",
        "SELECT DENSE_RANK() OVER () AS result FROM Invoice AS i",
        "SELECT FLOOR(i.total) AS result FROM Invoice AS i",
        "SELECT FIRST_VALUE(i.total) OVER () AS result FROM Invoice AS i",
        "SELECT LAG(i.total, i.invoice_id, 0) OVER () AS result FROM Invoice AS i",
        "SELECT LAST_VALUE(i.total) OVER () AS result FROM Invoice AS i",
        "SELECT LEAD(i.total, i.invoice_id, 0) OVER () AS result FROM Invoice AS i",
        "SELECT LENGTH(c.country) AS result FROM Customer AS c",
        "SELECT LOWER(c.country) AS result FROM Customer AS c",
        "SELECT MAX(i.total) AS result FROM Invoice AS i",
        "SELECT MIN(i.total) AS result FROM Invoice AS i",
        "SELECT NULLIF(i.total, 0) AS result FROM Invoice AS i",
        "SELECT RANK() OVER () AS result FROM Invoice AS i",
        "SELECT ROUND(i.total, i.invoice_id) AS result FROM Invoice AS i",
        "SELECT ROW_NUMBER() OVER () AS result FROM Invoice AS i",
        "SELECT SUBSTRING(c.country FROM c.customer_id FOR 2) AS result FROM Customer AS c",
        "SELECT SUM(i.total) AS result FROM Invoice AS i",
        "SELECT TRIM(c.country) AS result FROM Customer AS c",
        "SELECT TRIM('x' FROM c.country) AS result FROM Customer AS c",
        "SELECT TRIM(LEADING 'x' FROM c.country) AS result FROM Customer AS c",
        "SELECT UPPER(c.country) AS result FROM Customer AS c",
    ],
)
def test_accepts_every_documented_function_signature(sql, catalog, query_config) -> None:
    """The published function surface must remain usable with its exact portable signature."""
    query = parse_and_validate_modeled_sql(sql, {}, catalog, query_config)

    assert query.output_labels == ("result",)


def test_accepts_max_inside_a_nested_subquery(catalog, query_config) -> None:
    """Source-spelling validation must ignore a subquery opener before MAX."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE i.total = (SELECT MAX(i2.total) AS maximum_total FROM Invoice AS i2)",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_id",)


def test_accepts_select_one_only_inside_exists(catalog, query_config) -> None:
    """EXISTS has no visible result shape, so its conventional SELECT 1 needs no alias."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS "
        "(SELECT 1 FROM Customer AS c WHERE i.customer = c)",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_id",)

    with pytest.raises(OdaError, match="explicit AS alias"):
        parse_and_validate_modeled_sql(
            "SELECT 1 FROM Invoice AS i",
            {},
            catalog,
            query_config,
        )


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        ("SELECT ROUND(i.total, 1.5) AS result FROM Invoice AS i", "ROUND precision requires integer input"),
        ("SELECT ROUND(i.total, i.total) AS result FROM Invoice AS i", "ROUND precision requires integer input"),
        (
            "SELECT SUBSTRING(c.country FROM 1.5 FOR 2.5) AS result FROM Customer AS c",
            "SUBSTRING start requires integer input",
        ),
        ("SELECT LAG(i.total, 1.5) OVER () AS result FROM Invoice AS i", "window offset requires integer input"),
        ("SELECT LEAD(i.total, 1.5) OVER () AS result FROM Invoice AS i", "window offset requires integer input"),
        ("SELECT ROW_NUMBER(i.total) OVER () AS result FROM Invoice AS i", "ROW_NUMBER requires exactly zero arguments"),
        ("SELECT RANK(i.total) OVER () AS result FROM Invoice AS i", "RANK requires exactly zero arguments"),
        (
            "SELECT DENSE_RANK(i.total) OVER () AS result FROM Invoice AS i",
            "DENSE_RANK requires exactly zero arguments",
        ),
        ("SELECT CEIL(i.total, 'x') AS result FROM Invoice AS i", "CEIL requires exactly one argument"),
        ("SELECT CEILING(i.total, 'x') AS result FROM Invoice AS i", "CEIL requires exactly one argument"),
        ("SELECT FLOOR(i.total, 'x') AS result FROM Invoice AS i", "FLOOR requires exactly one argument"),
        ("SELECT LENGTH('x', 'bad') AS result FROM Invoice AS i", "LENGTH requires exactly one argument"),
        ("SELECT ROUND(i.total, 1, 2) AS result FROM Invoice AS i", "ROUND requires one or two arguments"),
        ("SELECT ROUND(i.total, 1, 'bad') AS result FROM Invoice AS i", "ROUND requires one or two arguments"),
        ("SELECT TRIM(1 FROM c.country) AS result FROM Customer AS c", "TRIM character requires string input"),
        ("SELECT CEIL(c.country) AS result FROM Customer AS c", "CEIL requires numeric input"),
        ("SELECT CONCAT(i.total, '!') AS result FROM Invoice AS i", "CONCAT requires string input"),
    ],
)
def test_rejects_nonportable_function_signatures_and_input_categories(
    sql, message, catalog, query_config
) -> None:
    """Every SQLGlot storage field in the function profile must be validated fail-closed."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


@pytest.mark.parametrize("function_name", ["IFNULL", "NVL", "LEN", "LCASE", "UCASE", "SUBSTR"])
def test_rejects_function_aliases_outside_the_published_lexical_surface(function_name, catalog, query_config) -> None:
    """SQLGlot canonicalization must not silently expand the ANSI-like public contract."""
    calls = {
        "IFNULL": "IFNULL(i.total, 0)",
        "NVL": "NVL(i.total, 0)",
        "LEN": "LEN(c.country)",
        "LCASE": "LCASE(c.country)",
        "UCASE": "UCASE(c.country)",
        "SUBSTR": "SUBSTR(c.country, 1, 2)",
    }

    with pytest.raises(OdaError, match="does not allow function"):
        parse_and_validate_modeled_sql(
            f"SELECT {calls[function_name]} AS result FROM "
            f"{'Invoice AS i' if function_name in {'IFNULL', 'NVL'} else 'Customer AS c'}",
            {},
            catalog,
            query_config,
        )


def test_preserves_expression_types_for_cte_and_rejects_incompatible_union_outputs(catalog, query_config) -> None:
    """Derived scopes must retain semantic types instead of widening them to unknown."""
    query = parse_and_validate_modeled_sql(
        "WITH totals AS ("
        "SELECT i.invoice_id AS invoice_id, SUM(i.total) AS total "
        "FROM Invoice AS i GROUP BY i.invoice_id"
        ") SELECT t.invoice_id AS invoice_id FROM totals AS t WHERE t.total > 1",
        {},
        catalog,
        query_config,
    )

    with pytest.raises(OdaError, match="UNION.*compatible semantic types"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS value FROM Invoice AS i "
            "UNION SELECT c.country AS value FROM Customer AS c",
            {},
            catalog,
            query_config,
        )

    assert query.output_labels == ("invoice_id",)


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


@pytest.mark.parametrize(
    ("sql", "budget"),
    [
        ("SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 21", "max_rows"),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1 OFFSET 51",
            "max_offset",
        ),
    ],
)
def test_rejects_static_query_budget_with_the_public_budget_error(
    sql, budget, catalog, query_config
) -> None:
    """Static guardrails are distinct from syntactic/semantic validation."""
    with pytest.raises(OdaError) as error:
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)

    assert error.value.code == "query_too_expensive"
    assert error.value.details == {"budget": budget}


@pytest.mark.parametrize(
    "sql",
    [
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.invoice_id IN (SELECT p.secret AS secret FROM physical_table AS p)"
        ),
        (
            "SELECT (SELECT p.secret AS secret FROM physical_table AS p) AS secret "
            "FROM Invoice AS i"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE EXISTS (SELECT p.secret AS secret FROM physical_table AS p)"
        ),
        (
            "WITH q AS (SELECT p.secret AS secret FROM physical_table AS p) "
            "SELECT q.secret AS secret FROM q AS q"
        ),
        (
            "SELECT q.secret AS secret FROM "
            "(SELECT p.secret AS secret FROM physical_table AS p) AS q"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "UNION SELECT p.secret AS invoice_id FROM physical_table AS p"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.invoice_id IN ("
            "SELECT p.secret AS invoice_id FROM physical_table AS p "
            "UNION SELECT c.customer_id AS invoice_id FROM Customer AS c"
            ")"
        ),
    ],
)
def test_rejects_physical_identifiers_in_every_nested_query_scope(sql, catalog, query_config) -> None:
    """A missing recursive scope check would let a physical source reach rewrite."""
    with pytest.raises(OdaError, match="unknown semantic Model"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_rejects_physical_column_in_an_expression_subquery(catalog, query_config) -> None:
    """Changing nested expression traversal to skip columns leaks physical names."""
    sql = (
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE i.invoice_id IN ("
        "SELECT c.mapped_secret AS invoice_id FROM Customer AS c"
        ")"
    )

    with pytest.raises(OdaError, match="unknown property"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_accepts_boolean_distinct_and_correlated_exists_with_semantic_scopes(catalog, query_config) -> None:
    """Boolean operators and EXISTS must not bypass scoped semantic validation."""
    query = parse_and_validate_modeled_sql(
        "SELECT COUNT(DISTINCT i.invoice_id) AS invoice_count FROM Invoice AS i "
        "WHERE (i.invoice_id = 1 AND i.total > 2) OR EXISTS ("
        "SELECT c.customer_id AS customer_id FROM Customer AS c "
        "WHERE i.__oda_customer_key = c.__oda_customer_id"
        ")",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_count",)


def test_preserves_cte_projection_type_for_parameter_validation(catalog, query_config) -> None:
    """Changing a CTE direct projection to unknown must reject this invalid date bind."""
    sql = (
        "WITH q AS (SELECT i.invoice_date AS d FROM Invoice AS i) "
        "SELECT q.d AS d FROM q AS q WHERE q.d >= :x"
    )

    with pytest.raises(OdaError, match="invalid value"):
        parse_and_validate_modeled_sql(sql, {"x": 3}, catalog, query_config)


def test_preserves_derived_table_projection_type_for_parameter_validation(catalog, query_config) -> None:
    """Changing derived-table projection lineage to unknown weakens typed binds."""
    sql = (
        "SELECT q.d AS d FROM ("
        "SELECT i.invoice_date AS d FROM Invoice AS i"
        ") AS q WHERE q.d >= :x"
    )

    with pytest.raises(OdaError, match="invalid value"):
        parse_and_validate_modeled_sql(sql, {"x": 3}, catalog, query_config)


def test_rejects_one_parameter_constrained_to_incompatible_semantic_types(catalog, query_config) -> None:
    """Changing constraint merging to last-write-wins must make this unsafe bind pass."""
    sql = (
        "WITH a AS ("
        "SELECT i.invoice_id AS id FROM Invoice AS i WHERE i.invoice_id = :x"
        "), b AS ("
        "SELECT j.invoice_date AS d FROM Invoice AS j WHERE j.invoice_date = :x"
        ") SELECT a.id AS id FROM a AS a"
    )

    with pytest.raises(OdaError, match="incompatible semantic types"):
        parse_and_validate_modeled_sql(sql, {"x": "2026-01-01"}, catalog, query_config)


def test_rejects_positional_parameter_placeholder(catalog, query_config) -> None:
    """Changing named-bind validation to accept '?' must make this query executable."""
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.invoice_id = ?"

    with pytest.raises(OdaError, match="named :parameter"):
        parse_and_validate_modeled_sql(sql, {"?": 1}, catalog, query_config)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT CAST(i.total AS JSONB) AS total FROM Invoice AS i",
        "SELECT CAST(i.total AS DECIMAL(40, 39)) AS total FROM Invoice AS i",
    ],
)
def test_rejects_nonportable_or_unbounded_cast_types(sql, catalog, query_config) -> None:
    """Changing portable type policy to accept arbitrary SQLGlot DataType is unsafe."""
    with pytest.raises(OdaError, match="CAST type"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_accepts_bounded_portable_decimal_cast(catalog, query_config) -> None:
    """A portable DECIMAL precision and scale remains part of the read profile."""
    query = parse_and_validate_modeled_sql(
        "SELECT CAST(i.total AS DECIMAL(12, 2)) AS total FROM Invoice AS i",
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("total",)


def test_rejects_nested_offset_outside_budget(catalog, query_config) -> None:
    """Changing scope budget checks to root-only must allow this expensive nested scan."""
    sql = (
        "SELECT x.invoice_id AS invoice_id FROM ("
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i OFFSET 999999999"
        ") AS x"
    )

    with pytest.raises(OdaError, match="max_offset"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_rejects_nested_limit_outside_budget(catalog, query_config) -> None:
    """Changing nested LIMIT validation to root-only allows avoidable excess work."""
    sql = (
        "SELECT x.invoice_id AS invoice_id FROM ("
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 21"
        ") AS x"
    )

    with pytest.raises(OdaError, match="max_rows"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_records_canonical_join_endpoints_with_scope_qualified_aliases(catalog, query_config) -> None:
    """Dropping relation identities would confuse same aliases in nested scopes."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "JOIN Customer AS c ON i.__oda_customer_key = c.__oda_customer_id",
        {},
        catalog,
        query_config,
    )

    assert query.model_aliases == {
        "scope_0.i": "Invoice",
        "scope_0.c": "Customer",
    }
    assert [(join.source_relation_id, join.target_relation_id) for join in query.validated_joins] == [
        ("scope_0.i", "scope_0.c"),
    ]


def test_keeps_semantic_aliases_distinct_between_nested_scopes(catalog, query_config) -> None:
    """Changing scope-qualified aliases to a flat dictionary would silently overwrite scopes."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
        "SELECT c.customer_id AS customer_id FROM Customer AS c "
        "WHERE i.__oda_customer_key = c.__oda_customer_id"
        ")",
        {},
        catalog,
        query_config,
    )

    assert query.model_aliases == {
        "scope_0.i": "Invoice",
        "scope_1.c": "Customer",
    }


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT secret.i.invoice_id AS invoice_id FROM Invoice AS i",
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE EXISTS ("
            "SELECT secret.c.customer_id AS customer_id FROM Customer AS c"
            ")"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "JOIN Customer AS c ON secret.i.invoice_id = c.customer_id"
        ),
    ],
)
def test_rejects_qualified_columns_in_root_nested_and_join_scopes(sql, catalog, query_config) -> None:
    """Physical database/schema qualifiers must never survive to SQL rewrite."""
    with pytest.raises(OdaError, match="qualified column identifiers"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_rejects_join_on_reference_to_a_later_alias(catalog, query_config) -> None:
    """The first JOIN ON may only see prior sources plus its own target."""
    sql = (
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "JOIN Customer AS c ON j.invoice_id = c.customer_id "
        "JOIN Invoice AS j ON i.invoice_id = j.invoice_id"
    )

    with pytest.raises(OdaError, match="unknown alias 'j'"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_rejects_join_on_subquery_reference_to_a_later_alias(catalog, query_config) -> None:
    """A correlated subquery in ON has the same declaration-order scope."""
    sql = (
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "JOIN Customer AS c ON i.invoice_id = c.customer_id AND EXISTS ("
        "SELECT x.invoice_id AS invoice_id FROM Invoice AS x "
        "WHERE j.invoice_id = x.invoice_id"
        ") "
        "JOIN Invoice AS j ON i.invoice_id = j.invoice_id"
    )

    with pytest.raises(OdaError, match="unknown alias 'j'"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i(fake)",
        (
            "WITH q(x) AS (SELECT i.invoice_id AS d FROM Invoice AS i) "
            "SELECT q.d AS d FROM q AS q"
        ),
        (
            "WITH q AS (SELECT i.invoice_id AS id FROM Invoice AS i), "
            "q AS (SELECT c.customer_id AS id FROM Customer AS c) "
            "SELECT q.id AS id FROM q AS q"
        ),
    ],
)
def test_rejects_alias_column_lists_and_duplicate_cte_names(sql, catalog, query_config) -> None:
    """Accepted aliases must expose exactly the columns used for validation."""
    with pytest.raises(OdaError, match="alias column list|reuses CTE alias"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


def test_rejects_physical_relation_in_union_owned_order_expression(catalog, query_config) -> None:
    """Skipping UNION-owned ORDER BY traversal leaks a physical nested query."""
    sql = (
        "SELECT i.invoice_id AS id FROM Invoice AS i "
        "UNION SELECT c.customer_id AS id FROM Customer AS c "
        "ORDER BY (SELECT p.secret AS secret FROM physical_table AS p) "
        "LIMIT 20 OFFSET 50"
    )

    with pytest.raises(OdaError, match="unknown semantic Model"):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)


@pytest.fixture()
def scalar_catalog():
    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "Event": {
                    "description": "An event with typed values.",
                    "source": "event",
                    "key": {"parts": ["event_id"]},
                    "title": "event_id",
                    "properties": {
                        "event_id": {"type": "int", "description": "Identity."},
                        "starts_at": {"type": "time", "description": "Start time."},
                        "state": {
                            "type": "enum",
                            "description": "Event lifecycle state.",
                            "values": {
                                "open": {"description": "Open event."},
                                "closed": {"description": "Closed event."},
                            },
                        },
                        "payload": {"type": "json", "description": "JSON payload."},
                    },
                },
            },
        }
    )
    return compile_semantic_catalog(tbox, "scalar-snapshot")


@pytest.mark.parametrize(
    ("sql", "parameters"),
    [
        (
            "SELECT e.event_id AS id FROM Event AS e WHERE e.starts_at = :value",
            {"value": {"not": "a time"}},
        ),
        (
            "SELECT e.event_id AS id FROM Event AS e WHERE e.state = :value",
            {"value": "deleted"},
        ),
        (
            "SELECT e.event_id AS id FROM Event AS e WHERE e.payload = :value",
            {"value": {"not": {"serializable"}}},
        ),
    ],
)
def test_rejects_invalid_time_enum_and_json_parameter_values(sql, parameters, scalar_catalog, query_config) -> None:
    """Skipping a declared scalar adapter must never make an unsafe bind valid."""
    with pytest.raises(OdaError, match="invalid value"):
        parse_and_validate_modeled_sql(sql, parameters, scalar_catalog, query_config)


def test_folds_unquoted_aliases_but_preserves_quoted_alias_case(catalog, query_config) -> None:
    """Case-sensitive duplicate checks would return colliding flat response keys."""
    with pytest.raises(OdaError, match="unique projection aliases"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS id, i.total AS ID FROM Invoice AS i",
            {},
            catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="reuses alias"):
        parse_and_validate_modeled_sql(
            "SELECT I.invoice_id AS id FROM Invoice AS I "
            "JOIN Customer AS i ON I.invoice_id = i.customer_id",
            {},
            catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="reuses CTE alias"):
        parse_and_validate_modeled_sql(
            "WITH Q AS (SELECT i.invoice_id AS id FROM Invoice AS i), "
            "q AS (SELECT c.customer_id AS id FROM Customer AS c) "
            "SELECT q.id AS id FROM q AS q",
            {},
            catalog,
            query_config,
        )

    query = parse_and_validate_modeled_sql(
        'SELECT i.invoice_id AS "ID", i.total AS "id" FROM Invoice AS i',
        {},
        catalog,
        query_config,
    )

    assert query.output_labels == ("ID", "id")


@pytest.fixture()
def composite_key_catalog():
    return compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "Customer": {
                        "description": "A customer with a tenant-scoped key.",
                        "source": "customer",
                        "key": {"parts": ["tenant_id", "customer_id"]},
                        "title": "customer_id",
                        "properties": {
                            "tenant_id": {"type": "string", "description": "Tenant."},
                            "customer_id": {"type": "int", "description": "Identity."},
                        },
                    }
                },
            }
        ),
        "composite-key-snapshot",
    )


@pytest.mark.parametrize(
    ("catalog_fixture", "alias"),
    [
        ("catalog", "__oda_ref_0"),
        ("catalog", '"__ODA_REF_0"'),
        ("composite_key_catalog", "__oda_ref_1"),
        ("composite_key_catalog", '"__ODA_REF_1"'),
    ],
)
def test_rejects_reserved_row_reference_output_aliases(
    request, catalog_fixture, query_config, alias
) -> None:
    """A visible alias must not capture generated root-reference key columns."""
    with pytest.raises(OdaError, match="reserved"):
        parse_and_validate_modeled_sql(
            f"SELECT c.customer_id AS {alias} FROM Customer AS c",
            {},
            request.getfixturevalue(catalog_fixture),
            query_config,
        )


def test_normalizes_unquoted_identifiers_in_relation_schemas_and_metadata(catalog, query_config) -> None:
    """Validated identifiers must match the PostgreSQL-visible schema and aliases."""
    joined = parse_and_validate_modeled_sql(
        "SELECT I.invoice_id AS ID FROM Invoice AS I "
        "JOIN Customer AS C ON I.__oda_customer_key = C.__oda_customer_id",
        {},
        catalog,
        query_config,
    )

    assert joined.output_labels == ("id",)
    assert joined.model_aliases == {"scope_0.i": "Invoice", "scope_0.c": "Customer"}
    assert [(join.source_alias, join.target_alias, join.source_relation_id, join.target_relation_id) for join in joined.validated_joins] == [
        ("i", "c", "scope_0.i", "scope_0.c")
    ]

    cte = parse_and_validate_modeled_sql(
        "WITH Q AS (SELECT I.invoice_id AS ID FROM Invoice AS I) "
        "SELECT Q.id AS RESULT FROM Q AS Q",
        {},
        catalog,
        query_config,
    )
    assert cte.output_labels == ("result",)
    assert cte.model_aliases == {"scope_1.i": "Invoice"}

    derived = parse_and_validate_modeled_sql(
        "SELECT D.id AS RESULT FROM (SELECT I.invoice_id AS ID FROM Invoice AS I) AS D",
        {},
        catalog,
        query_config,
    )
    assert derived.output_labels == ("result",)
    assert derived.model_aliases == {"scope_1.i": "Invoice"}

    with pytest.raises(OdaError, match="unknown property"):
        parse_and_validate_modeled_sql(
            'WITH Q AS (SELECT I.invoice_id AS ID FROM Invoice AS I) '
            'SELECT Q."ID" AS result FROM Q AS Q',
            {},
            catalog,
            query_config,
        )

    quoted = parse_and_validate_modeled_sql(
        'SELECT "I".invoice_id AS "ID" FROM Invoice AS "I"',
        {},
        catalog,
        query_config,
    )
    assert quoted.output_labels == ("ID",)
    assert quoted.model_aliases == {"scope_0.I": "Invoice"}


def test_rejects_union_by_name_and_unknown_union_flags(catalog, query_config) -> None:
    """Union modifiers must be explicitly allowed by the portable read profile."""
    with pytest.raises(OdaError, match="UNION modifier"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS id FROM Invoice AS i "
            "UNION BY NAME "
            "SELECT c.customer_id AS id FROM Customer AS c",
            {},
            catalog,
            query_config,
        )

    statement = exp.Union(
        this=exp.Select(),
        expression=exp.Select(),
        kind="CORRESPONDING",
    )
    with pytest.raises(OdaError, match="UNION modifier"):
        validate_read_profile(statement)
