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
                    },
                },
            }
        ),
        "relationships",
    )


@pytest.fixture()
def query_config() -> QueryConfig:
    return QueryConfig(max_rows=20, max_offset=50)


def test_catalog_join_allows_only_its_exact_hidden_key_predicate(relationship_catalog, query_config) -> None:
    """Replacing catalog matching with arbitrary ON logic must reject the query."""
    sql = (
        "SELECT i.invoice_id AS invoice_id, c.country AS country "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.__oda_customer_key = c.__oda_customer_id"
    )

    query = parse_and_validate_modeled_sql(sql, {}, relationship_catalog, query_config)

    assert query.validated_joins[0].template.navigation_name == "customer"
    assert query.validated_joins[0].source_alias == "i"
    assert query.validated_joins[0].target_alias == "c"

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            sql.replace("i.__oda_customer_key = c.__oda_customer_id", "1 = 1"),
            {},
            relationship_catalog,
            query_config,
        )

    with pytest.raises(OdaError, match="canonical Link"):
        parse_and_validate_modeled_sql(
            sql.replace(
                "i.__oda_customer_key = c.__oda_customer_id",
                "c.__oda_customer_id = i.__oda_customer_key AND c.country = 'US'",
            ),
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


def test_root_measure_preaggregated_by_root_key_is_safe(relationship_catalog, query_config) -> None:
    """Rejecting a root-key grouped CTE would forbid a grain-safe repair."""
    query = parse_and_validate_modeled_sql(
        "WITH per_invoice AS ("
        "SELECT i.invoice_id AS invoice_id, SUM(i.total) AS invoice_total "
        "FROM Invoice AS i JOIN InvoiceLine AS line "
        "ON i.__oda_invoice_id = line.__oda_invoice_key "
        "GROUP BY i.invoice_id"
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


def test_through_link_rejects_a_direct_endpoint_join(query_config) -> None:
    """Bypassing the generated bridge would turn an M:N Link into a false direct join."""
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

    with pytest.raises(OdaError, match="full canonical Link bridge"):
        parse_and_validate_modeled_sql(
            "SELECT u.user_id AS user_id FROM User AS u JOIN Account AS a "
            "ON u.__oda_user_id = a.__oda_account_id",
            {},
            catalog,
            query_config,
        )
