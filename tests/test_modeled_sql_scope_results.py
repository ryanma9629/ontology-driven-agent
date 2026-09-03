"""Scope-sensitive Link compilation checked against independent physical queries."""

import pytest
import sqlalchemy as sa

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.abox.modeled_sql.execute import ModeledSqlExecutor
from oda.abox.modeled_sql.rewrite import rewrite_modeled_sql
from oda.abox.modeled_sql.validate import parse_and_validate_modeled_sql
from oda.runtime.config import QueryConfig
from oda.tbox.loader import load_tbox


CASES = [
    (
        "SELECT p.playlist_id AS id FROM Playlist AS p JOIN Track AS t ON p.tracks = t "
        "UNION ALL "
        "SELECT p.playlist_id AS id FROM Playlist AS p JOIN Track AS t ON p.tracks = t ORDER BY id",
        "SELECT p.playlist_id AS id FROM chinook.playlist AS p "
        "JOIN chinook.playlist_track AS b ON p.playlist_id = b.playlist_id "
        "JOIN chinook.track AS t ON b.track_id = t.track_id UNION ALL "
        "SELECT b.playlist_id AS id FROM chinook.playlist_track AS b ORDER BY id",
    ),
    (
        "WITH matched AS (SELECT p.playlist_id AS id FROM Playlist AS p "
        "WHERE EXISTS (SELECT 1 FROM Track AS t WHERE p.tracks = t)) "
        "SELECT m.id AS id FROM matched AS m UNION ALL "
        "SELECT p.playlist_id AS id FROM Playlist AS p "
        "WHERE NOT EXISTS (SELECT 1 FROM Track AS t WHERE p.tracks = t) ORDER BY id",
        "SELECT p.playlist_id AS id FROM chinook.playlist AS p ORDER BY id",
    ),
    (
        "WITH matched AS (SELECT p.track_id AS id FROM Track AS p "
        "JOIN Playlist AS t ON p.playlists = t) "
        "SELECT m.id AS id FROM matched AS m UNION ALL "
        "SELECT t.track_id AS id FROM Playlist AS p JOIN Track AS t ON p.tracks = t ORDER BY id",
        "SELECT b.track_id AS id FROM chinook.playlist_track AS b UNION ALL "
        "SELECT b.track_id AS id FROM chinook.playlist_track AS b ORDER BY id",
    ),
]


@pytest.mark.parametrize(("modeled_sql", "reference_sql"), CASES)
def test_through_link_scope_compiles(modeled_sql, reference_sql):
    catalog = compile_semantic_catalog(load_tbox("examples/chinook/tbox.yaml"), "scope-test")
    validated = parse_and_validate_modeled_sql(modeled_sql, {}, catalog, QueryConfig())
    physical = rewrite_modeled_sql(validated, catalog)
    assert "__oda_link_" in physical.sql


@pytest.mark.parametrize(("modeled_sql", "reference_sql"), CASES)
def test_through_link_scope_results_match_physical_sql(engine, modeled_sql, reference_sql):
    catalog = compile_semantic_catalog(load_tbox("examples/chinook/tbox.yaml"), "scope-test")
    config = QueryConfig()
    validated = parse_and_validate_modeled_sql(modeled_sql, {}, catalog, config)
    physical = rewrite_modeled_sql(validated, catalog)
    result = ModeledSqlExecutor(engine).execute(physical, {}, config)
    with engine.connect() as connection:
        expected = connection.execute(sa.text(reference_sql)).mappings().all()
    assert result.items == [dict(row) for row in expected[:physical.effective_limit]]
    assert result.truncated == (len(expected) > physical.effective_limit)
