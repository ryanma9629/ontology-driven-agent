"""Behavior tests for canonical Modeled SQL relationship predicates."""

from __future__ import annotations

import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
from oda.errors import OdaError
from oda.runtime.config import QueryConfig
from oda.tbox.loader import parse_tbox


@pytest.fixture()
def relationship_catalog():
    """A real catalog with to-one, to-many, and repeated target roles."""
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
                    },
                    "Invoice": {
                        "description": "An invoice.",
                        "source": "invoice",
                        "key": {"parts": ["invoice_id"]},
                        "title": "invoice_id",
                        "properties": {
                            "invoice_id": {"type": "int", "description": "Identity."},
                            "total": {"type": "decimal", "description": "Invoice total."},
                            "customer_key": {
                                "type": "int",
                                "source": "customer_id",
                                "visibility": "internal",
                                "description": "Billed customer key.",
                            },
                            "shipping_customer_key": {
                                "type": "int",
                                "source": "shipping_customer_id",
                                "visibility": "internal",
                                "description": "Shipping customer key.",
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
                            },
                            "shipping_customer": {
                                "target": "Customer",
                                "description": "Shipping customer.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_one",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {
                                    "name": "shipping_invoices",
                                    "description": "Customer shipping invoices.",
                                },
                                "binding": {
                                    "direct": {
                                        "pairs": [
                                            {
                                                "source_property": "shipping_customer_key",
                                                "target_property": "customer_id",
                                            }
                                        ]
                                    }
                                },
                            },
                            "lines": {
                                "target": "InvoiceLine",
                                "description": "Invoice lines.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "exactly_one",
                                },
                                "inverse": {"name": "invoice", "description": "Owning invoice."},
                                "binding": {
                                    "direct": {
                                        "pairs": [
                                            {
                                                "source_property": "invoice_id",
                                                "target_property": "invoice_key",
                                            }
                                        ]
                                    }
                                },
                            },
                        },
                    },
                    "InvoiceLine": {
                        "description": "An invoice line.",
                        "source": "invoice_line",
                        "key": {"parts": ["line_id"]},
                        "title": "line_id",
                        "properties": {
                            "line_id": {"type": "int", "description": "Identity."},
                            "amount": {"type": "decimal", "description": "Line amount."},
                            "invoice_key": {
                                "type": "int",
                                "source": "invoice_id",
                                "visibility": "internal",
                                "description": "Owning invoice key.",
                            },
                        },
                        "links": {
                            "allocations": {
                                "target": "LineAllocation",
                                "description": "Line allocations.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "exactly_one",
                                },
                                "inverse": {"name": "line", "description": "Allocated line."},
                                "binding": {
                                    "direct": {
                                        "pairs": [
                                            {
                                                "source_property": "line_id",
                                                "target_property": "line_key",
                                            }
                                        ]
                                    }
                                },
                            }
                        },
                    },
                    "LineAllocation": {
                        "description": "An allocation of one invoice line.",
                        "source": "line_allocation",
                        "key": {"parts": ["allocation_id"]},
                        "title": "allocation_id",
                        "properties": {
                            "allocation_id": {"type": "int", "description": "Identity."},
                            "line_key": {
                                "type": "int",
                                "source": "line_id",
                                "visibility": "internal",
                                "description": "Allocated invoice line key.",
                            },
                        },
                    },
                },
            }
        ),
        "relationships",
    )


@pytest.fixture()
def derived_relation_catalog():
    """Independent Models deliberately share no asserted business Link."""
    return compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "Employee": {
                        "description": "An employee.",
                        "source": "employee",
                        "key": {"parts": ["employee_id"]},
                        "title": "employee_id",
                        "properties": {
                            "employee_id": {"type": "int", "description": "Identity."},
                            "email": {"type": "string", "description": "Work email."},
                        },
                    },
                    "Customer": {
                        "description": "A customer.",
                        "source": "customer",
                        "key": {"parts": ["customer_id"]},
                        "title": "customer_id",
                        "properties": {
                            "customer_id": {"type": "int", "description": "Identity."},
                            "email": {"type": "string", "description": "Customer email."},
                        },
                    },
                },
            }
        ),
        "derived-relations",
    )


@pytest.fixture()
def query_config() -> QueryConfig:
    return QueryConfig(max_rows=20, max_offset=50)


def test_accepts_typed_cte_to_cte_derived_relation_comparison(derived_relation_catalog, query_config) -> None:
    """Two labelled analytical results may compare public compatible outputs."""
    query = parse_and_validate_modeled_sql(
        "WITH employee_email AS (SELECT LOWER(e.email) AS email FROM Employee AS e), "
        "customer_email AS (SELECT LOWER(c.email) AS email FROM Customer AS c) "
        "SELECT employee_email.email AS email FROM employee_email AS employee_email "
        "JOIN customer_email AS customer_email ON employee_email.email = customer_email.email",
        {},
        derived_relation_catalog,
        query_config,
    )

    assert query.output_labels == ("email",)
    assert query.validated_joins == ()


def test_accepts_typed_subquery_to_subquery_derived_relation_comparison(derived_relation_catalog, query_config) -> None:
    """The same constrained comparison works for explicitly aliased subqueries."""
    query = parse_and_validate_modeled_sql(
        "SELECT employee_email.email AS email "
        "FROM (SELECT LOWER(e.email) AS email FROM Employee AS e) AS employee_email "
        "LEFT JOIN (SELECT LOWER(c.email) AS email FROM Customer AS c) AS customer_email "
        "ON employee_email.email = customer_email.email",
        {},
        derived_relation_catalog,
        query_config,
    )

    assert query.output_labels == ("email",)
    assert query.validated_joins == ()


@pytest.mark.parametrize(
    ("sql", "message"),
    [
        (
            "WITH employee_email AS (SELECT e.email AS email FROM Employee AS e) "
            "SELECT e.employee_id AS employee_id FROM Employee AS e "
            "JOIN employee_email AS employee_email ON e.email = employee_email.email",
            "Model-to-Derived Relation",
        ),
        (
            "WITH employee_email AS (SELECT e.email AS email FROM Employee AS e), "
            "customer_id AS (SELECT c.customer_id AS email FROM Customer AS c) "
            "SELECT employee_email.email AS email FROM employee_email AS employee_email "
            "JOIN customer_id AS customer_id ON employee_email.email = customer_id.email",
            "incompatible semantic types",
        ),
        (
            "WITH employee_email AS (SELECT e.email AS email FROM Employee AS e), "
            "customer_email AS (SELECT c.email AS email FROM Customer AS c) "
            "SELECT employee_email.email AS email FROM employee_email AS employee_email "
            "JOIN customer_email AS customer_email ON LOWER(employee_email.email) = customer_email.email",
            "Derived Relation JOIN.*direct output-column equalities",
        ),
    ],
)
def test_rejects_unsafe_derived_relation_join(sql, message, derived_relation_catalog, query_config) -> None:
    """Derived comparisons never become an inferred Model relationship."""
    with pytest.raises(OdaError, match=message):
        parse_and_validate_modeled_sql(sql, {}, derived_relation_catalog, query_config)


def test_catalog_join_uses_the_declared_tbox_link(relationship_catalog, query_config) -> None:
    """A Model join names its Link role instead of generated hidden keys."""
    sql = (
        "SELECT i.invoice_id AS invoice_id, c.country AS country "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.customer = c"
    )

    query = parse_and_validate_modeled_sql(sql, {}, relationship_catalog, query_config)

    assert query.validated_joins[0].template.navigation_name == "customer"
    assert query.validated_joins[0].source_alias == "i"
    assert query.validated_joins[0].target_alias == "c"

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            sql.replace("i.customer = c", "1 = 1"),
            {},
            relationship_catalog,
            query_config,
        )


def test_catalog_link_join_accepts_link_direction_independent_of_join_order(relationship_catalog, query_config) -> None:
    """The semantic Link may point from the newly joined Model back to the root."""
    query = parse_and_validate_modeled_sql(
        "SELECT c.customer_id AS customer_id, i.invoice_id AS invoice_id "
        "FROM Customer AS c JOIN Invoice AS i ON i.customer = c",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("customer_id", "invoice_id")

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            "SELECT c.customer_id AS customer_id, i.invoice_id AS invoice_id "
            "FROM Customer AS c JOIN Invoice AS i ON i.total = c",
            {},
            relationship_catalog,
            query_config,
        )



def test_correlated_exists_and_not_exists_require_canonical_link(relationship_catalog, query_config) -> None:
    """A public comparison must not become a bypass for relationship existence."""
    for prefix in ("EXISTS", "NOT EXISTS"):
        sql = (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE "
            f"{prefix} (SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id AND c.country = 'US')"
        )
        query = parse_and_validate_modeled_sql(sql, {}, relationship_catalog, query_config)
        assert query.output_labels == ("invoice_id",)

    reverse = parse_and_validate_modeled_sql(
        "SELECT c.customer_id AS customer_id FROM Customer AS c WHERE EXISTS ("
        "SELECT 1 FROM Invoice AS i WHERE i.customer = c)",
        {},
        relationship_catalog,
        query_config,
    )
    assert reverse.output_labels == ("customer_id",)

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.invoice_id = c.customer_id)",
            {},
            relationship_catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id "
            "AND i.invoice_id = c.customer_id)",
            {},
            relationship_catalog,
            query_config,
        )


def test_same_target_roles_are_distinguished_by_their_hidden_key_template(relationship_catalog, query_config) -> None:
    """Choosing a Link by target model rather than role must be impossible."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "JOIN Customer AS c ON c.__oda_customer_id = i.__oda_shipping_customer_key",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.validated_joins[0].template.navigation_name == "shipping_customer"


def test_root_measure_after_to_many_join_is_rejected_but_child_measure_is_safe(relationship_catalog, query_config) -> None:
    """Removing aggregate lineage protection must expose fan-out double counting."""
    join = "FROM Invoice AS i JOIN InvoiceLine AS line ON i.__oda_invoice_id = line.__oda_invoice_key"

    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            f"SELECT SUM(i.total) AS revenue {join}",
            {},
            relationship_catalog,
            query_config,
        )

    query = parse_and_validate_modeled_sql(
        f"SELECT SUM(line.amount) AS line_revenue {join}",
        {},
        relationship_catalog,
        query_config,
    )
    assert query.output_labels == ("line_revenue",)


def test_measure_source_is_checked_after_its_own_to_many_link(relationship_catalog, query_config) -> None:
    """A safe child measure becomes unsafe when that child is expanded again."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT SUM(line.amount) AS line_revenue "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key "
            "JOIN LineAllocation AS allocation "
            "ON line.__oda_line_id = allocation.__oda_line_key",
            {},
            relationship_catalog,
            query_config,
        )


def test_measure_source_is_checked_when_a_many_side_reaches_it(relationship_catalog, query_config) -> None:
    """A to-one target repeats when its source model has many matching rows."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT SUM(c.customer_id) AS customer_total "
            "FROM Invoice AS i JOIN Customer AS c "
            "ON i.__oda_customer_key = c.__oda_customer_id",
            {},
            relationship_catalog,
            query_config,
        )


def test_fanout_diagnostic_uses_only_public_model_key_and_link_terms(relationship_catalog, query_config) -> None:
    """The repair explains the failed proof without exposing compiler-owned keys."""
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "SELECT SUM(i.total) AS revenue "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key",
            {},
            relationship_catalog,
            query_config,
        )

    assert "Invoice Key" in error.value.message
    assert "Invoice.lines Link" in error.value.message
    assert "__oda_" not in error.value.message
    assert error.value.details == {"repair_class": "fanout_aggregate_requires_preaggregation"}


def test_fanout_diagnostic_names_inverse_link_role(relationship_catalog, query_config) -> None:
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "SELECT SUM(c.customer_id) AS customer_total "
            "FROM Invoice AS i JOIN Customer AS c "
            "ON i.__oda_customer_key = c.__oda_customer_id",
            {}, relationship_catalog, query_config,
        )

    assert "Customer.invoices Link" in error.value.message
    assert "__oda_" not in error.value.message


def test_fanout_diagnostic_names_shortest_multi_hop_link_path(relationship_catalog, query_config) -> None:
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "SELECT SUM(i.total) AS revenue FROM Invoice AS i "
            "JOIN Customer AS c ON i.__oda_customer_key = c.__oda_customer_id "
            "JOIN Invoice AS other ON c.invoices = other",
            {}, relationship_catalog, query_config,
        )

    assert "Invoice.customer" in error.value.message
    assert "Customer.invoices" in error.value.message
    assert "__oda_" not in error.value.message


def test_fanout_diagnostic_prefers_shorter_link_path_even_if_joined_later(
    relationship_catalog, query_config
) -> None:
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "SELECT SUM(i.total) AS revenue FROM Invoice AS i "
            "JOIN Customer AS c ON i.__oda_customer_key = c.__oda_customer_id "
            "JOIN Invoice AS other ON c.invoices = other "
            "JOIN InvoiceLine AS line ON i.lines = line",
            {}, relationship_catalog, query_config,
        )

    assert "Invoice.lines Link" in error.value.message
    assert "Customer.invoices" not in error.value.message


def test_fanout_diagnostic_retains_public_link_path_through_ctes(relationship_catalog, query_config) -> None:
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "WITH repeated AS ("
            "SELECT i.total AS measure FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key"
            "), renamed AS (SELECT repeated.measure AS amount FROM repeated AS repeated) "
            "SELECT SUM(renamed.amount) AS revenue FROM renamed AS renamed",
            {}, relationship_catalog, query_config,
        )

    assert "Invoice.lines" in error.value.message
    assert "__oda_" not in error.value.message


def test_nonroot_measure_fanout_provenance_survives_cte(relationship_catalog, query_config) -> None:
    with pytest.raises(OdaError, match="fan-out") as error:
        parse_and_validate_modeled_sql(
            "WITH repeated AS ("
            "SELECT c.customer_id AS customer_measure FROM Invoice AS i JOIN Customer AS c "
            "ON i.__oda_customer_key = c.__oda_customer_id"
            ") SELECT SUM(repeated.customer_measure) AS customer_total "
            "FROM repeated AS repeated",
            {}, relationship_catalog, query_config,
        )

    assert "Customer.invoices" in error.value.message


def test_distinct_complete_nonroot_key_restores_source_grain(relationship_catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "WITH customers AS ("
        "SELECT DISTINCT c.customer_id AS customer_id "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.__oda_customer_key = c.__oda_customer_id"
        ") SELECT SUM(customers.customer_id) AS customer_total FROM customers AS customers",
        {}, relationship_catalog, query_config,
    )

    assert query.output_labels == ("customer_total",)


@pytest.mark.parametrize("aggregate", ["MIN", "MAX"])
def test_root_extrema_remain_safe_after_to_many_join(aggregate, relationship_catalog, query_config) -> None:
    """Repeating one root value cannot change an extrema aggregate."""
    query = parse_and_validate_modeled_sql(
        f"SELECT {aggregate}(i.total) AS total "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("total",)


def test_extrema_mixing_a_to_many_property_remains_rejected(relationship_catalog, query_config) -> None:
    """MIN/MAX are safe only when their expression stays within one source grain."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT MAX(i.total + line.amount) AS total "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key",
            {},
            relationship_catalog,
            query_config,
        )


def test_scalar_distinct_does_not_repair_a_root_measure_fanout(relationship_catalog, query_config) -> None:
    """De-duplicating equal values is not the same as de-duplicating identities."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT SUM(DISTINCT i.total) AS revenue "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key",
            {},
            relationship_catalog,
            query_config,
        )


def test_root_measure_is_safe_when_to_many_target_is_bound_by_its_complete_key(
    relationship_catalog, query_config
) -> None:
    """A complete target Key equality proves at most one joined row per root."""
    query = parse_and_validate_modeled_sql(
        "SELECT SUM(i.total) AS revenue "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key "
        "WHERE line.line_id = :line_id",
        {"line_id": 1},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("revenue",)


def test_nonkey_filter_does_not_prove_a_to_many_target_is_singleton(relationship_catalog, query_config) -> None:
    """A matching value is not a durable uniqueness guarantee."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT SUM(i.total) AS revenue "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key "
            "WHERE line.amount = :amount",
            {"amount": "1.00"},
            relationship_catalog,
            query_config,
        )


def test_cte_projection_cannot_hide_an_expanded_root_measure(relationship_catalog, query_config) -> None:
    """An outer aggregate must retain an inner scope's fan-out provenance."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH expanded AS ("
            "SELECT i.total AS total FROM Invoice AS i "
            "JOIN InvoiceLine AS line ON i.__oda_invoice_id = line.__oda_invoice_key"
            ") SELECT SUM(expanded.total) AS revenue FROM expanded AS expanded",
            {},
            relationship_catalog,
            query_config,
        )


def test_cte_fanout_lineage_cannot_bypass_extrema_exception(relationship_catalog, query_config) -> None:
    """An outer MAX cannot prove an inner mixed-grain expression duplicate-safe."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH expanded AS ("
            "SELECT i.total + line.amount AS value FROM Invoice AS i "
            "JOIN InvoiceLine AS line ON i.__oda_invoice_id = line.__oda_invoice_key"
            ") SELECT MAX(expanded.value) AS maximum FROM expanded AS expanded",
            {},
            relationship_catalog,
            query_config,
        )


def test_derived_relation_join_drops_unproven_measure_grain(relationship_catalog, query_config) -> None:
    """An analytical equality join has no asserted multiplicity contract."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH first_invoice AS ("
            "SELECT i.invoice_id AS invoice_id, i.total AS total FROM Invoice AS i"
            "), second_invoice AS ("
            "SELECT i.invoice_id AS invoice_id, i.total AS total FROM Invoice AS i"
            ") SELECT SUM(first_invoice.total) AS revenue "
            "FROM first_invoice AS first_invoice "
            "JOIN second_invoice AS second_invoice "
            "ON first_invoice.invoice_id = second_invoice.invoice_id",
            {},
            relationship_catalog,
            query_config,
        )


def test_distinct_complete_root_key_restores_cte_root_grain(relationship_catalog, query_config) -> None:
    """A Derived Relation with exactly one root row per Key may be aggregated later."""
    query = parse_and_validate_modeled_sql(
        "WITH per_invoice AS ("
        "SELECT DISTINCT i.invoice_id AS invoice_id, i.total AS total "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key"
        ") SELECT SUM(per_invoice.total) AS revenue FROM per_invoice AS per_invoice",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("revenue",)


def test_distinct_does_not_restore_root_grain_when_a_child_value_survives(
    relationship_catalog, query_config
) -> None:
    """DISTINCT(root Key, child value) can still retain several rows per root."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH expanded AS ("
            "SELECT DISTINCT i.invoice_id AS invoice_id, i.total AS total, line.amount AS amount "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key"
            ") SELECT SUM(expanded.total) AS revenue FROM expanded AS expanded",
            {},
            relationship_catalog,
            query_config,
        )


@pytest.mark.parametrize("join_kind", ["JOIN", "LEFT JOIN"])
def test_distinct_root_key_and_group_allows_root_measure_sum_within_each_group(
    join_kind, relationship_catalog, query_config
) -> None:
    """One root may reach many groups, but appears only once within each group."""
    query = parse_and_validate_modeled_sql(
        "WITH pairs AS ("
        "SELECT DISTINCT i.invoice_id AS root_key, line.amount AS group_value, i.total AS root_measure "
        f"FROM Invoice AS i {join_kind} InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key"
        ") SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
        "FROM pairs AS pairs GROUP BY pairs.group_value",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("group_value", "total")


def test_root_key_and_group_proof_survives_a_direct_cte_projection(
    relationship_catalog, query_config
) -> None:
    query = parse_and_validate_modeled_sql(
        "WITH pairs AS ("
        "SELECT DISTINCT i.invoice_id AS root_key, line.amount AS group_value, i.total AS root_measure "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key"
        "), renamed AS ("
        "SELECT pairs.root_key AS invoice_key, pairs.group_value AS segment, "
        "pairs.root_measure AS amount FROM pairs AS pairs"
        ") SELECT renamed.segment AS segment, SUM(renamed.amount) AS total "
        "FROM renamed AS renamed GROUP BY renamed.segment",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("segment", "total")


def test_root_key_and_group_proof_survives_a_derived_subquery(
    relationship_catalog, query_config
) -> None:
    query = parse_and_validate_modeled_sql(
        "SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
        "FROM (SELECT DISTINCT i.invoice_id AS root_key, line.amount AS group_value, "
        "i.total AS root_measure FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key) AS pairs "
        "GROUP BY pairs.group_value",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("group_value", "total")


def test_root_key_and_group_proof_does_not_discard_an_extra_child_dimension(
    relationship_catalog, query_config
) -> None:
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH pairs AS ("
            "SELECT DISTINCT i.invoice_id AS root_key, line.amount AS group_value, "
            "line.line_id AS detail, i.total AS root_measure "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key"
            ") SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
            "FROM pairs AS pairs GROUP BY pairs.group_value",
            {},
            relationship_catalog,
            query_config,
        )


def test_group_by_hidden_child_dimension_does_not_prove_visible_key_group_grain(
    relationship_catalog, query_config
) -> None:
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "WITH pairs AS ("
            "SELECT i.invoice_id AS root_key, line.amount AS group_value, i.total AS root_measure "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key "
            "GROUP BY i.invoice_id, line.amount, i.total, line.line_id"
            ") SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
            "FROM pairs AS pairs GROUP BY pairs.group_value",
            {},
            relationship_catalog,
            query_config,
        )


def test_group_by_exact_visible_key_group_proves_outer_aggregate(
    relationship_catalog, query_config
) -> None:
    query = parse_and_validate_modeled_sql(
        "WITH pairs AS ("
        "SELECT i.invoice_id AS root_key, line.amount AS group_value, i.total AS root_measure "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key "
        "GROUP BY i.invoice_id, line.amount, i.total"
        ") SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
        "FROM pairs AS pairs GROUP BY pairs.group_value",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("group_value", "total")


def test_root_group_proof_requires_every_composite_root_key_part(query_config) -> None:
    catalog = compile_semantic_catalog(
        parse_tbox({
            "version": 4,
            "object_types": {
                "Order": {
                    "description": "A tenant-scoped order.",
                    "source": "orders",
                    "key": {"parts": ["tenant_id", "order_id"]},
                    "title": "order_id",
                    "properties": {
                        "tenant_id": {"type": "int", "description": "Tenant."},
                        "order_id": {"type": "int", "description": "Order."},
                        "amount": {"type": "decimal", "description": "Amount."},
                    },
                    "links": {
                        "lines": {
                            "target": "OrderLine",
                            "description": "Order lines.",
                            "multiplicity": {"targets_per_source": "zero_or_many", "sources_per_target": "exactly_one"},
                            "inverse": {"name": "order", "description": "Owning order."},
                            "binding": {"direct": {"pairs": [
                                {"source_property": "tenant_id", "target_property": "order_tenant_id"},
                                {"source_property": "order_id", "target_property": "order_id"},
                            ]}},
                        }
                    },
                },
                "OrderLine": {
                    "description": "An order line.",
                    "source": "order_line",
                    "key": {"parts": ["line_id"]},
                    "title": "line_id",
                    "properties": {
                        "line_id": {"type": "int", "description": "Line."},
                        "order_tenant_id": {"type": "int", "description": "Tenant link."},
                        "order_id": {"type": "int", "description": "Order link."},
                    },
                },
            },
        }),
        "composite-root-grain",
    )
    partial_key_sql = (
        "WITH pairs AS ("
        "SELECT DISTINCT o.tenant_id AS first_key, o.tenant_id AS duplicate_key, "
        "line.line_id AS group_value, o.amount AS root_measure "
        "FROM Order AS o JOIN OrderLine AS line ON o.lines = line"
        ") SELECT pairs.group_value AS group_value, SUM(pairs.root_measure) AS total "
        "FROM pairs AS pairs GROUP BY pairs.group_value"
    )
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(partial_key_sql, {}, catalog, query_config)

    complete_key_sql = partial_key_sql.replace("o.tenant_id AS duplicate_key", "o.order_id AS second_key")
    query = parse_and_validate_modeled_sql(complete_key_sql, {}, catalog, query_config)
    assert query.output_labels == ("group_value", "total")

    counted = parse_and_validate_modeled_sql(
        "SELECT COUNT(DISTINCT (o.tenant_id, o.order_id)) AS order_count "
        "FROM Order AS o JOIN OrderLine AS line ON o.lines = line",
        {},
        catalog,
        query_config,
    )
    assert counted.output_labels == ("order_count",)
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT COUNT(DISTINCT o.tenant_id) AS order_count "
            "FROM Order AS o JOIN OrderLine AS line ON o.lines = line",
            {},
            catalog,
            query_config,
        )


def test_grouping_complete_root_key_restores_cte_root_grain(relationship_catalog, query_config) -> None:
    """A GROUP BY over a complete root Key produces at most one row per Key."""
    query = parse_and_validate_modeled_sql(
        "WITH per_invoice AS ("
        "SELECT i.invoice_id AS invoice_id, i.total AS total "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key "
        "GROUP BY i.invoice_id, i.total"
        ") SELECT SUM(per_invoice.total) AS revenue FROM per_invoice AS per_invoice",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("revenue",)


def test_grouping_by_root_key_does_not_repair_a_root_measure_fanout(relationship_catalog, query_config) -> None:
    """Grouping after expansion must not hide a duplicated root measure."""
    with pytest.raises(OdaError, match="fan-out"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id, SUM(i.total) AS revenue "
            "FROM Invoice AS i JOIN InvoiceLine AS line "
            "ON i.__oda_invoice_id = line.__oda_invoice_key "
            "GROUP BY i.invoice_id",
            {},
            relationship_catalog,
            query_config,
        )


def test_root_measure_preaggregated_before_expansion_is_safe(relationship_catalog, query_config) -> None:
    """A CTE that establishes invoice grain before joining remains safe."""
    query = parse_and_validate_modeled_sql(
        "WITH per_invoice AS ("
        "SELECT i.invoice_id AS invoice_id, SUM(i.total) AS invoice_total "
        "FROM Invoice AS i GROUP BY i.invoice_id"
        ") SELECT p.invoice_total AS invoice_total FROM per_invoice AS p",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_total",)


def test_count_distinct_root_key_is_safe_after_to_many_join(relationship_catalog, query_config) -> None:
    """Treating every root aggregate as unsafe would reject the documented repair."""
    query = parse_and_validate_modeled_sql(
        "SELECT COUNT(DISTINCT i.invoice_id) AS invoice_count "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.output_labels == ("invoice_count",)


def test_self_link_uses_its_named_role_not_the_target_model(query_config) -> None:
    """Matching a self relationship by shortest path would make manager ambiguous."""
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "Employee": {
                        "description": "An employee.",
                        "source": "employee",
                        "key": {"parts": ["employee_id"]},
                        "title": "employee_id",
                        "properties": {
                            "employee_id": {"type": "int", "description": "Identity."},
                            "manager_key": {
                                "type": "int",
                                "visibility": "internal",
                                "description": "Manager key.",
                            },
                        },
                        "links": {
                            "manager": {
                                "target": "Employee",
                                "description": "Line manager.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_one",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {"name": "reports", "description": "Direct reports."},
                                "binding": {
                                    "direct": {
                                        "pairs": [
                                            {
                                                "source_property": "manager_key",
                                                "target_property": "employee_id",
                                            }
                                        ]
                                    }
                                },
                            }
                        },
                    }
                },
            }
        ),
        "self-link",
    )

    query = parse_and_validate_modeled_sql(
        "SELECT e.employee_id AS employee_id FROM Employee AS e "
        "JOIN Employee AS manager "
        "ON e.__oda_manager_key = manager.__oda_employee_id",
        {},
        catalog,
        query_config,
    )

    assert query.validated_joins[0].template.navigation_name == "manager"


def test_through_link_endpoint_misuse_keeps_the_public_link_repair_hint(query_config) -> None:
    """A public query must never be told to author Oda's private bridge."""
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "User": {
                        "description": "A user.",
                        "source": "app_user",
                        "key": {"parts": ["user_id"]},
                        "title": "user_id",
                        "properties": {"user_id": {"type": "int", "description": "Identity."}},
                        "links": {
                            "accounts": {
                                "target": "Account",
                                "description": "Associated accounts.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {"name": "users", "description": "Associated users."},
                                "binding": {
                                    "through": {
                                        "join_table": "user_account",
                                        "source_columns": ["user_id"],
                                        "target_columns": ["account_id"],
                                    }
                                },
                            }
                        },
                    },
                    "Account": {
                        "description": "An account.",
                        "source": "account",
                        "key": {"parts": ["account_id"]},
                        "title": "account_id",
                        "properties": {"account_id": {"type": "int", "description": "Identity."}},
                    },
                },
            }
        ),
        "through-link",
    )

    with pytest.raises(OdaError) as error:
        parse_and_validate_modeled_sql(
            "SELECT u.user_id AS user_id FROM User AS u JOIN Account AS a "
            "ON u.user_id = a.account_id",
            {},
            catalog,
            query_config,
        )

    assert error.value.details == {"repair_class": "canonical_link_required"}
    assert "canonical public Link predicate" in error.value.message
    assert error.value.hint == (
        "Use u.accounts = a. "
        "Oda expands through Links privately."
    )
    assert "bridge" not in error.value.message.lower()
    assert "bridge" not in error.value.hint.lower()
def test_through_link_requires_and_records_the_complete_generated_bridge(query_config) -> None:
    """Pure M:N navigation is exactly two catalog-owned hidden-key hops."""
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "User": {
                        "description": "A user.",
                        "source": "app_user",
                        "key": {"parts": ["user_id"]},
                        "title": "user_id",
                        "properties": {"user_id": {"type": "int", "description": "Identity."}},
                        "links": {
                            "accounts": {
                                "target": "Account",
                                "description": "Associated accounts.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {"name": "users", "description": "Associated users."},
                                "binding": {
                                    "through": {
                                        "join_table": "user_account",
                                        "source_columns": ["user_id"],
                                        "target_columns": ["account_id"],
                                    }
                                },
                            }
                        },
                    },
                    "Account": {
                        "description": "An account.",
                        "source": "account",
                        "key": {"parts": ["account_id"]},
                        "title": "account_id",
                        "properties": {"account_id": {"type": "int", "description": "Identity."}},
                    },
                },
            }
        ),
        "through-link",
    )

    forward = parse_and_validate_modeled_sql(
        "SELECT u.user_id AS user_id, a.account_id AS account_id "
        "FROM User AS u "
        "JOIN __oda_bridge_user_accounts AS ua "
        "ON u.__oda_user_id = ua.__oda_bridge_source_user_id "
        "JOIN Account AS a "
        "ON ua.__oda_bridge_target_account_id = a.__oda_account_id",
        {},
        catalog,
        query_config,
    )
    inverse = parse_and_validate_modeled_sql(
        "SELECT a.account_id AS account_id, u.user_id AS user_id "
        "FROM Account AS a "
        "JOIN __oda_bridge_account_users AS au "
        "ON a.__oda_account_id = au.__oda_bridge_source_account_id "
        "JOIN User AS u "
        "ON au.__oda_bridge_target_user_id = u.__oda_user_id",
        {},
        catalog,
        query_config,
    )

    assert [(join.source_alias, join.target_alias, join.template.navigation_name) for join in forward.validated_joins] == [
        ("u", "a", "accounts")
    ]
    assert [(join.source_alias, join.target_alias, join.template.navigation_name) for join in inverse.validated_joins] == [
        ("a", "u", "users")
    ]
    assert forward.validated_joins[0].join_kind == "INNER"
    assert inverse.validated_joins[0].join_kind == "INNER"

    forward_left = parse_and_validate_modeled_sql(
        "SELECT u.user_id AS user_id, a.account_id AS account_id "
        "FROM User AS u "
        "LEFT JOIN __oda_bridge_user_accounts AS ua "
        "ON u.__oda_user_id = ua.__oda_bridge_source_user_id "
        "LEFT JOIN Account AS a "
        "ON ua.__oda_bridge_target_account_id = a.__oda_account_id",
        {},
        catalog,
        query_config,
    )
    inverse_left = parse_and_validate_modeled_sql(
        "SELECT a.account_id AS account_id, u.user_id AS user_id "
        "FROM Account AS a "
        "LEFT OUTER JOIN __oda_bridge_account_users AS au "
        "ON a.__oda_account_id = au.__oda_bridge_source_account_id "
        "LEFT OUTER JOIN User AS u "
        "ON au.__oda_bridge_target_user_id = u.__oda_user_id",
        {},
        catalog,
        query_config,
    )
    assert forward_left.validated_joins[0].join_kind == "LEFT"
    assert inverse_left.validated_joins[0].join_kind == "LEFT"

    for join_operator in ("LEFT SEMI JOIN", "LEFT ANTI JOIN"):
        with pytest.raises(OdaError, match="INNER or LEFT"):
            parse_and_validate_modeled_sql(
                "SELECT u.user_id AS user_id, a.account_id AS account_id "
                "FROM User AS u "
                f"{join_operator} __oda_bridge_user_accounts AS ua "
                "ON u.__oda_user_id = ua.__oda_bridge_source_user_id "
                f"{join_operator} Account AS a "
                "ON ua.__oda_bridge_target_account_id = a.__oda_account_id",
                {},
                catalog,
                query_config,
            )

    with pytest.raises(OdaError, match="same JOIN kind"):
        parse_and_validate_modeled_sql(
            "SELECT u.user_id AS user_id, a.account_id AS account_id "
            "FROM User AS u "
            "INNER JOIN __oda_bridge_user_accounts AS ua "
            "ON u.__oda_user_id = ua.__oda_bridge_source_user_id "
            "LEFT JOIN Account AS a "
            "ON ua.__oda_bridge_target_account_id = a.__oda_account_id",
            {},
            catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="same JOIN kind"):
        parse_and_validate_modeled_sql(
            "SELECT a.account_id AS account_id, u.user_id AS user_id "
            "FROM Account AS a "
            "LEFT JOIN __oda_bridge_account_users AS au "
            "ON a.__oda_account_id = au.__oda_bridge_source_account_id "
            "INNER JOIN User AS u "
            "ON au.__oda_bridge_target_user_id = u.__oda_user_id",
            {},
            catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="full canonical Link bridge"):
        parse_and_validate_modeled_sql(
            "SELECT u.user_id AS user_id FROM User AS u "
            "JOIN __oda_bridge_user_accounts AS ua "
            "ON u.__oda_user_id = ua.__oda_bridge_source_user_id",
            {},
            catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="full canonical Link bridge"):
        parse_and_validate_modeled_sql(
            "SELECT COUNT(1) AS bridge_count "
            "FROM __oda_bridge_user_accounts AS ua",
            {},
            catalog,
            query_config,
        )


def test_through_link_requires_every_composite_key_pair(query_config) -> None:
    """A bridge must not accept one half of either composite endpoint key."""
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "User": {
                        "description": "A tenant-scoped user.",
                        "source": "app_user",
                        "key": {"parts": ["tenant_id", "user_id"]},
                        "title": "user_id",
                        "properties": {
                            "tenant_id": {"type": "int", "description": "Tenant identity."},
                            "user_id": {"type": "int", "description": "User identity."},
                        },
                        "links": {
                            "accounts": {
                                "target": "Account",
                                "description": "Associated accounts.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {"name": "users", "description": "Associated users."},
                                "binding": {
                                    "through": {
                                        "join_table": "user_account",
                                        "source_columns": ["tenant_id", "user_id"],
                                        "target_columns": ["region_id", "account_id"],
                                    }
                                },
                            }
                        },
                    },
                    "Account": {
                        "description": "A region-scoped account.",
                        "source": "account",
                        "key": {"parts": ["region_id", "account_id"]},
                        "title": "account_id",
                        "properties": {
                            "region_id": {"type": "int", "description": "Region identity."},
                            "account_id": {"type": "int", "description": "Account identity."},
                        },
                    },
                },
            }
        ),
        "composite-through-link",
    )

    query = parse_and_validate_modeled_sql(
        "SELECT u.user_id AS user_id, a.account_id AS account_id "
        "FROM User AS u "
        "JOIN __oda_bridge_user_accounts AS ua "
        "ON ua.__oda_bridge_source_user_id = u.__oda_user_id "
        "AND u.__oda_tenant_id = ua.__oda_bridge_source_tenant_id "
        "JOIN Account AS a "
        "ON a.__oda_region_id = ua.__oda_bridge_target_region_id "
        "AND ua.__oda_bridge_target_account_id = a.__oda_account_id",
        {},
        catalog,
        query_config,
    )

    assert [(join.source_alias, join.target_alias, join.template.navigation_name) for join in query.validated_joins] == [
        ("u", "a", "accounts")
    ]

    with pytest.raises(OdaError, match="full canonical Link bridge"):
        parse_and_validate_modeled_sql(
            "SELECT u.user_id AS user_id FROM User AS u "
            "JOIN __oda_bridge_user_accounts AS ua "
            "ON u.__oda_tenant_id = ua.__oda_bridge_source_tenant_id "
            "JOIN Account AS a "
            "ON ua.__oda_bridge_target_region_id = a.__oda_region_id "
            "AND ua.__oda_bridge_target_account_id = a.__oda_account_id",
            {},
            catalog,
            query_config,
        )


@pytest.mark.parametrize(
    "sql",
    [
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id "
            "AND i.total > c.customer_id)"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id "
            "AND i.total + 1 = c.customer_id)"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id "
            "AND CASE WHEN i.total > 0 THEN c.customer_id ELSE 0 END = c.customer_id)"
        ),
        (
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
            "SELECT c.customer_id AS customer_id FROM Customer AS c "
            "WHERE i.__oda_customer_key = c.__oda_customer_id "
            "AND (i.total > c.customer_id OR c.country = 'US'))"
        ),
    ],
)
def test_exists_rejects_every_extra_outer_local_predicate(sql, relationship_catalog, query_config) -> None:
    """Only the one canonical correlation may cross an EXISTS scope."""
    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(sql, {}, relationship_catalog, query_config)


@pytest.mark.parametrize(
    ("join_operator", "expected_kind"),
    [("JOIN", "INNER"), ("INNER JOIN", "INNER"), ("LEFT JOIN", "LEFT"), ("LEFT OUTER JOIN", "LEFT")],
)
def test_direct_relationship_joins_accept_only_supported_plain_kinds(
    join_operator, expected_kind, relationship_catalog, query_config
) -> None:
    """The catalog records the only join operators with a root-grain contract."""
    query = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        f"{join_operator} Customer AS c ON i.__oda_customer_key = c.__oda_customer_id",
        {},
        relationship_catalog,
        query_config,
    )

    assert query.validated_joins[0].join_kind == expected_kind


@pytest.mark.parametrize(
    "join_operator",
    ["LEFT SEMI JOIN", "LEFT ANTI JOIN", "RIGHT JOIN", "FULL OUTER JOIN", "CROSS JOIN", "NATURAL JOIN", "ASOF JOIN"],
)
def test_direct_relationship_joins_reject_every_unsupported_modifier(
    join_operator, relationship_catalog, query_config
) -> None:
    """Side, kind, and method must combine to ordinary INNER or LEFT only."""
    with pytest.raises(OdaError, match="INNER or LEFT"):
        parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            f"{join_operator} Customer AS c ON i.__oda_customer_key = c.__oda_customer_id",
            {},
            relationship_catalog,
            query_config,
        )


def test_parenthesized_canonical_join_and_exists_correlation_are_equivalent(relationship_catalog, query_config) -> None:
    """Parentheses normalize away without widening canonical matching."""
    joined = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "JOIN Customer AS c ON (i.__oda_customer_key = c.__oda_customer_id)",
        {},
        relationship_catalog,
        query_config,
    )
    exists = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE EXISTS ("
        "SELECT c.customer_id AS customer_id FROM Customer AS c "
        "WHERE (i.__oda_customer_key = c.__oda_customer_id))",
        {},
        relationship_catalog,
        query_config,
    )

    assert joined.validated_joins[0].template.navigation_name == "customer"
    assert exists.output_labels == ("invoice_id",)
