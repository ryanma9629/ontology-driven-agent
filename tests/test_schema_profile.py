"""Tests for internal A-Box schema profiling used by the web demo."""

from __future__ import annotations


def _table(report: dict, name: str) -> dict:
    return next(table for table in report["tables"] if table["name"] == name)


def test_schema_profile_reports_physical_structure_without_authoring_roles(engine) -> None:
    from oda.abox.schema_profile import profile_database_schema

    report = profile_database_schema(engine, schemas=["chinook"], sample_limit=3)

    assert report["source"] == "postgresql"
    assert report["schemas"] == ["chinook"]
    assert report["summary"]["table_count"] >= 11

    album = _table(report, "album")
    assert album["kind"] == "table"
    assert album["row_count"] > 0
    assert album["primary_key"] == ["album_id"]
    assert "source_role" not in album
    assert {column["name"] for column in album["columns"]} >= {"album_id", "title", "artist_id"}
    assert any(fk["columns"] == ["artist_id"] and fk["target_table"] == "artist" for fk in album["foreign_keys"])

    title = next(column for column in album["columns"] if column["name"] == "title")
    assert title["profile"]["null_count"] == 0
    assert 0 < len(title["profile"]["sample_values"]) <= 3


def test_schema_profile_keeps_join_tables_as_plain_source_structure(engine) -> None:
    from oda.abox.schema_profile import profile_database_schema

    report = profile_database_schema(engine, schemas=["chinook"], sample_limit=0)

    playlist_track = _table(report, "playlist_track")
    assert "source_role" not in playlist_track
    assert {fk["target_table"] for fk in playlist_track["foreign_keys"]} == {"playlist", "track"}
