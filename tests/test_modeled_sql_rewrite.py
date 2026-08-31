"""Golden tests for physical SQL rendered from validated Modeled SQL."""

from __future__ import annotations

import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.rewrite import rewrite_modeled_sql
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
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
                            "shipping_customer_key": {
                                "type": "int",
                                "source": "shipping_customer_id",
                                "visibility": "internal",
                                "description": "Shipping customer binding.",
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
                                    "description": "Shipping invoices.",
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


def test_rewrite_materializes_only_hidden_keys_for_the_validated_link(catalog, query_config) -> None:
    """An unused Link mapping must not be read into an otherwise valid Model CTE."""
    validated = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id, c.country AS country "
        "FROM Invoice AS i JOIN Customer AS c "
        "ON i.__oda_customer_key = c.__oda_customer_id",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert '"__oda_source_invoice"."customer_id" AS "__oda_customer_key"' in physical.sql
    assert "shipping_customer_id" not in physical.sql


def test_rewrite_materializes_exists_link_keys_but_not_unrelated_link_keys(catalog, query_config) -> None:
    """Canonical EXISTS uses are validated relationship uses, not an exception to least exposure."""
    validated = parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE EXISTS (SELECT c.customer_id AS customer_id FROM Customer AS c "
        "WHERE i.__oda_customer_key = c.__oda_customer_id AND c.country = 'US')",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert '"__oda_source_invoice"."customer_id" AS "__oda_customer_key"' in physical.sql
    assert "shipping_customer_id" not in physical.sql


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


def test_rewrite_expands_a_through_tbox_link_without_bridge_sql(catalog, query_config) -> None:
    """A public Link join compiles its private bridge and both key predicates."""
    validated = parse_and_validate_modeled_sql(
        "SELECT p.playlist_id AS playlist_id, t.name AS track_name "
        "FROM Playlist AS p JOIN Track AS t ON p.tracks = t",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "playlist_track" AS "__oda_bridge_source_playlist_tracks"' in physical.sql
    assert 'JOIN "__oda_bridge_playlist_tracks" AS "__oda_link_0"' in physical.sql
    assert '"p"."__oda_playlist_id" = "__oda_link_0"."__oda_bridge_source_playlist_id"' in physical.sql
    assert '"__oda_link_0"."__oda_bridge_target_track_id" = "t"."__oda_track_id"' in physical.sql
    assert tuple(column.name for column in physical.output_columns) == ("playlist_id", "track_name")


@pytest.mark.parametrize("operator", ["EXISTS", "NOT EXISTS"])
def test_rewrite_expands_a_public_through_link_inside_correlated_exists(catalog, query_config, operator) -> None:
    """A through Link correlation remains public even when its bridge is local to EXISTS."""
    validated = parse_and_validate_modeled_sql(
        "SELECT p.playlist_id AS playlist_id FROM Playlist AS p "
        f"WHERE {operator} (SELECT 1 FROM Track AS t WHERE p.tracks = t AND t.name = 'Rock')",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "playlist_track" AS "__oda_bridge_source_playlist_tracks"' in physical.sql
    assert 'JOIN "__oda_bridge_playlist_tracks" AS "__oda_link_0"' in physical.sql
    assert '"p"."__oda_playlist_id" = "__oda_link_0"."__oda_bridge_source_playlist_id"' in physical.sql
    assert '"__oda_link_0"."__oda_bridge_target_track_id" = "t"."__oda_track_id"' in physical.sql
    assert '"p"."tracks"' not in physical.sql


def test_rewrite_expands_a_reverse_public_through_link_inside_correlated_exists(catalog, query_config) -> None:
    """The Link source may be local to EXISTS while its target is the outer Model."""
    validated = parse_and_validate_modeled_sql(
        "SELECT p.playlist_id AS playlist_id FROM Playlist AS p "
        "WHERE EXISTS (SELECT 1 FROM Track AS t WHERE t.playlists = p AND t.name = 'Rock')",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "playlist_track" AS "__oda_bridge_source_track_playlists"' in physical.sql
    assert 'JOIN "__oda_bridge_track_playlists" AS "__oda_link_0"' in physical.sql
    assert '"t"."__oda_track_id" = "__oda_link_0"."__oda_bridge_source_track_id"' in physical.sql
    assert '"__oda_link_0"."__oda_bridge_target_playlist_id" = "p"."__oda_playlist_id"' in physical.sql


def test_rewrite_expands_a_public_through_link_in_exists_inside_a_cte(catalog, query_config) -> None:
    """The bridge belongs to the EXISTS scope, not to its enclosing CTE."""
    validated = parse_and_validate_modeled_sql(
        "WITH matching_playlists AS ("
        "SELECT p.playlist_id AS playlist_id FROM Playlist AS p "
        "WHERE EXISTS (SELECT 1 FROM Track AS t WHERE p.tracks = t AND t.name = 'Rock')"
        ") SELECT m.playlist_id AS playlist_id FROM matching_playlists AS m",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    exists_from = 'EXISTS(SELECT 1 AS "__oda_exists" FROM "__oda_model_track" AS "t" '
    bridge_join = 'INNER JOIN "__oda_bridge_playlist_tracks" AS "__oda_link_0"'
    assert exists_from in physical.sql
    assert physical.sql.index(exists_from) < physical.sql.index(bridge_join)
    assert 'FROM "__oda_model_playlist" AS "p" INNER JOIN "__oda_bridge_playlist_tracks"' not in physical.sql


def test_rewrite_expands_reverse_order_through_tbox_link_without_forward_alias_reference(
    catalog, query_config
) -> None:
    """A through Link may point from the joined Model back to the FROM Model."""
    validated = parse_and_validate_modeled_sql(
        "SELECT t.track_id AS track_id, p.playlist_id AS playlist_id "
        "FROM Track AS t LEFT JOIN Playlist AS p ON p.tracks = t",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    bridge_join = (
        'LEFT JOIN "__oda_bridge_playlist_tracks" AS "__oda_link_0" '
        'ON "t"."__oda_track_id" = "__oda_link_0"."__oda_bridge_target_track_id"'
    )
    playlist_join = (
        'LEFT JOIN "__oda_model_playlist" AS "p" '
        'ON "__oda_link_0"."__oda_bridge_source_playlist_id" = "p"."__oda_playlist_id"'
    )
    assert bridge_join in physical.sql
    assert playlist_join in physical.sql
    assert physical.sql.index(bridge_join) < physical.sql.index(playlist_join)


def test_rewrite_keeps_through_links_in_their_validated_cte_scope(catalog, query_config) -> None:
    """Repeated SQL aliases in nested scopes cannot exchange through-Link bridges."""
    validated = parse_and_validate_modeled_sql(
        "WITH matching_tracks AS ("
        "SELECT p.track_id AS track_id FROM Track AS p "
        "JOIN Playlist AS t ON p.playlists = t"
        ") "
        "SELECT p.playlist_id AS playlist_id, t.track_id AS track_id "
        "FROM Playlist AS p JOIN Track AS t ON p.tracks = t",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    outer_from = 'FROM "__oda_model_playlist" AS "p"'
    outer_bridge = (
        'JOIN "__oda_bridge_playlist_tracks" AS "__oda_link_0" '
        'ON "p"."__oda_playlist_id" = "__oda_link_0"."__oda_bridge_source_playlist_id"'
    )
    assert outer_from in physical.sql
    assert outer_bridge in physical.sql
    assert physical.sql.index(outer_from) < physical.sql.index(outer_bridge)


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


def test_rewrite_preserves_a_typed_derived_relation_join_without_link_keys(catalog, query_config) -> None:
    """A CTE comparison is rewritten through semantic Model CTEs, not a Link."""
    validated = parse_and_validate_modeled_sql(
        "WITH invoice_ids AS (SELECT i.invoice_id AS id FROM Invoice AS i), "
        "customer_ids AS (SELECT c.customer_id AS id FROM Customer AS c) "
        "SELECT invoice_ids.id AS id FROM invoice_ids AS invoice_ids "
        "JOIN customer_ids AS customer_ids ON invoice_ids.id = customer_ids.id",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_invoice" AS "i"' in physical.sql
    assert 'FROM "__oda_model_customer" AS "c"' in physical.sql
    assert '"invoice_ids"."id" = "customer_ids"."id"' in physical.sql
    assert tuple(column.name for column in physical.output_columns) == ("id",)
    assert "__oda_customer_key" not in physical.sql
    assert "__oda_customer_id" not in physical.sql


def test_rewrite_keeps_a_model_named_cte_in_its_consumer_scope(catalog, query_config) -> None:
    """A CTE body sees the Model, but its consumer sees the same-named CTE."""
    validated = parse_and_validate_modeled_sql(
        "WITH Customer AS (SELECT source.customer_id AS customer_id FROM Customer AS source) "
        "SELECT c.customer_id AS customer_id FROM Customer AS c",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_customer" AS "source"' in physical.sql
    assert 'FROM "customer" AS "c"' in physical.sql
    assert "__oda_ref_" not in physical.sql


def test_rewrite_keeps_nested_cte_shadowing_local_to_its_subquery(catalog, query_config) -> None:
    """An inner CTE named as a Model must not hide the outer semantic Model."""
    validated = parse_and_validate_modeled_sql(
        "SELECT c.customer_id AS customer_id FROM Customer AS c "
        "WHERE c.customer_id IN ("
        "WITH Customer AS (SELECT source.customer_id AS customer_id FROM Customer AS source) "
        "SELECT inner_customer.customer_id AS customer_id FROM Customer AS inner_customer"
        ")",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_customer" AS "c"' in physical.sql
    assert 'FROM "__oda_model_customer" AS "source"' in physical.sql
    assert 'FROM "customer" AS "inner_customer"' in physical.sql


def test_rewrite_distinct_non_key_projection_does_not_add_a_row_key(catalog, query_config) -> None:
    """Adding a hidden key to DISTINCT would change the query's result grain."""
    validated = parse_and_validate_modeled_sql(
        "SELECT DISTINCT c.country AS country FROM Customer AS c",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert physical.key_columns == ()
    assert "__oda_ref_" not in physical.sql
    assert '"__oda_customer_id"' not in physical.sql


def test_rewrite_distinct_full_key_projection_uses_the_visible_key(catalog, query_config) -> None:
    """A DISTINCT projection may retain references only through an already-visible full key."""
    validated = parse_and_validate_modeled_sql(
        "SELECT DISTINCT c.customer_id AS customer_id, c.country AS country FROM Customer AS c",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert physical.key_columns == ("customer_id",)
    assert "__oda_ref_" not in physical.sql


def test_rewrite_retains_zero_as_a_semantic_limit(catalog, query_config) -> None:
    """LIMIT 0 is an explicit empty result, not an absent LIMIT."""
    validated = parse_and_validate_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c LIMIT 0",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert physical.effective_limit == 0
    assert physical.sql.endswith("LIMIT 1")


def test_rewrite_folds_all_unquoted_semantic_identifiers_before_quote_rendering(
    catalog, query_config
) -> None:
    """PostgreSQL folding must survive deterministic identifier quoting."""
    validated = parse_and_validate_modeled_sql(
        "SELECT C.Country AS Country FROM Customer AS C "
        "GROUP BY c.Country ORDER BY Country",
        {},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_customer" AS "c"' in physical.sql
    assert '"c"."country" AS "country"' in physical.sql
    assert 'GROUP BY "c"."country"' in physical.sql
    assert 'ORDER BY "country"' in physical.sql


def test_rewrite_preserves_quoted_identifiers_and_literals_while_folding_unquoted_ones(
    catalog, query_config
) -> None:
    """Explicit quotes, literals, and named parameter spelling are semantic input."""
    validated = parse_and_validate_modeled_sql(
        'SELECT "C".Country AS "Country" FROM Customer AS "C" '
        "WHERE \"C\".country = :Country AND 'MiXeD' = 'MiXeD' "
        'ORDER BY "Country"',
        {"Country": "US"},
        catalog,
        query_config,
    )

    physical = rewrite_modeled_sql(validated, catalog)

    assert 'FROM "__oda_model_customer" AS "C"' in physical.sql
    assert '"C"."country" AS "Country"' in physical.sql
    assert 'WHERE "C"."country" = :Country AND \'MiXeD\' = \'MiXeD\'' in physical.sql
    assert 'ORDER BY "Country"' in physical.sql


def test_rewrite_rejects_a_catalog_different_from_the_validated_snapshot(catalog, query_config) -> None:
    """Semantic names alone cannot authorize a changed physical mapping."""
    validated = parse_and_validate_modeled_sql(
        "SELECT c.country AS country FROM Customer AS c",
        {},
        catalog,
        query_config,
    )
    replacement_catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 4,
                "object_types": {
                    "Customer": {
                        "description": "A replacement mapping.",
                        "source": "secret_customer",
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
        "replacement-snapshot",
    )

    with pytest.raises(OdaError, match="different ontology snapshot") as raised:
        rewrite_modeled_sql(validated, replacement_catalog)

    assert "secret_customer" not in raised.value.message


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
