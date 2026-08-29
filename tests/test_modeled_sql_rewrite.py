"""Golden tests for physical SQL rendered from validated Modeled SQL."""

from __future__ import annotations

import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.rewrite import rewrite_modeled_sql
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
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
                    },
                    "Invoice": {
                        "description": "An invoice.",
                        "source": "invoice",
                        "key": {"parts": ["invoice_id"]},
                        "title": "invoice_id",
                        "properties": {
                            "invoice_id": {"type": "int", "description": "Identity."},
                            "total": {"type": "decimal", "description": "Total."},
                            "customer_key": {
                                "type": "int",
                                "source": "customer_id",
                                "visibility": "internal",
                                "description": "Customer binding.",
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
                                "inverse": {"name": "invoices", "description": "Invoices."},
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
                    "Playlist": {
                        "description": "A playlist.",
                        "source": "playlist",
                        "key": {"parts": ["playlist_id"]},
                        "title": "playlist_id",
                        "properties": {
                            "playlist_id": {"type": "int", "description": "Identity."},
                        },
                        "links": {
                            "tracks": {
                                "target": "Track",
                                "description": "Playlist tracks.",
                                "multiplicity": {
                                    "targets_per_source": "zero_or_many",
                                    "sources_per_target": "zero_or_many",
                                },
                                "inverse": {"name": "playlists", "description": "Track playlists."},
                                "binding": {
                                    "through": {
                                        "join_table": "playlist_track",
                                        "source_columns": ["playlist_id"],
                                        "target_columns": ["track_id"],
                                    }
                                },
                            }
                        },
                    },
                    "Track": {
                        "description": "A track.",
                        "source": "track",
                        "key": {"parts": ["track_id"]},
                        "title": "track_id",
                        "properties": {
                            "track_id": {"type": "int", "description": "Identity."},
                            "name": {"type": "string", "description": "Name."},
                        },
                    },
                },
            }
        ),
        "rewrite-test",
    )


@pytest.fixture()
def query_config() -> QueryConfig:
    return QueryConfig(max_rows=20, max_offset=50)


def test_rewrite_uses_physical_mapping_without_exposing_it(catalog, query_config) -> None:
    validated = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id, c.country AS country "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.__oda_customer_key = c.__oda_customer_id",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog, dialect="postgres")

    assert 'FROM "invoice" AS "__oda_source_invoice"' in physical.sql
    assert '"__oda_model_invoice"' in physical.sql
    assert '"__oda_customer_key" = "c"."__oda_customer_id"' in physical.sql
    assert tuple(column.name for column in physical.output_columns) == ("invoice_id", "country")
    assert "__oda_customer_key" not in [column.name for column in physical.output_columns]


def test_rewrite_materializes_a_through_bridge_only_as_generated_cte(catalog, query_config) -> None:
    validated = parse_and_validate_modeled_sql(
        "SELECT p.playlist_id AS playlist_id, t.name AS track_name "
        "FROM Playlist AS p "
        "JOIN __oda_bridge_playlist_tracks AS bridge "
        "ON p.__oda_playlist_id = bridge.__oda_bridge_source_playlist_id "
        "JOIN Track AS t "
        "ON bridge.__oda_bridge_target_track_id = t.__oda_track_id",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "playlist_track" AS "__oda_bridge_source_playlist_tracks"' in physical.sql
    assert '"__oda_bridge_playlist_tracks"' in physical.sql
    assert tuple(column.name for column in physical.output_columns) == ("playlist_id", "track_name")


def test_rewrite_replaces_models_but_preserves_user_ctes(catalog, query_config) -> None:
    validated = parse_and_validate_modeled_sql(
        "WITH recent AS (SELECT i.invoice_id AS invoice_id FROM Invoice AS i) "
        "SELECT r.invoice_id AS invoice_id FROM recent AS r",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert '"recent" AS' in physical.sql
    assert 'FROM "__oda_model_invoice" AS "i"' in physical.sql


def test_rewrite_supports_a_composite_self_navigation(query_config) -> None:
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "Employee": {
                        "description": "An employee.",
                        "source": "employee",
                        "key": {"parts": ["tenant_id", "employee_id"]},
                        "title": "employee_id",
                        "properties": {
                            "tenant_id": {"type": "int", "description": "Tenant."},
                            "employee_id": {"type": "int", "description": "Identity."},
                            "manager_tenant": {
                                "type": "int",
                                "visibility": "internal",
                                "description": "Manager tenant binding.",
                            },
                            "manager_key": {
                                "type": "int",
                                "visibility": "internal",
                                "description": "Manager identity binding.",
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
                                "inverse": {"name": "reports", "description": "Reports."},
                                "binding": {
                                    "direct": {
                                        "pairs": [
                                            {
                                                "source_property": "manager_tenant",
                                                "target_property": "tenant_id",
                                            },
                                            {
                                                "source_property": "manager_key",
                                                "target_property": "employee_id",
                                            },
                                        ]
                                    }
                                },
                            }
                        },
                    }
                },
            }
        ),
        "composite-self",
    )
    validated = parse_and_validate_modeled_sql(
        "SELECT e.employee_id AS employee_id, manager.employee_id AS manager_id "
        "FROM Employee AS e JOIN Employee AS manager "
        "ON e.__oda_manager_tenant = manager.__oda_tenant_id "
        "AND e.__oda_manager_key = manager.__oda_employee_id",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_employee" AS "e"' in physical.sql
    assert 'JOIN "__oda_model_employee" AS "manager"' in physical.sql
    assert tuple(column.name for column in physical.output_columns) == ("employee_id", "manager_id")
