"""Tests for source database inspection used before T-Box authoring."""

from __future__ import annotations

import json

from oda.transport.cli.main import main


def _table(report: dict, name: str) -> dict:
    return next(table for table in report["tables"] if table["name"] == name)


def test_inspect_database_reports_tables_columns_keys_and_profiles(engine) -> None:
    from oda.abox.inspection import inspect_database

    report = inspect_database(engine, schemas=["public"], sample_limit=3)

    assert report["source"] == "postgresql"
    assert report["schemas"] == ["public"]
    assert report["summary"]["table_count"] >= 11

    album = _table(report, "album")
    assert album["kind"] == "table"
    assert album["row_count"] > 0
    assert album["primary_key"] == ["album_id"]
    assert {column["name"] for column in album["columns"]} >= {"album_id", "title", "artist_id"}
    assert any(fk["columns"] == ["artist_id"] and fk["target_table"] == "artist" for fk in album["foreign_keys"])

    title = next(column for column in album["columns"] if column["name"] == "title")
    assert title["profile"]["null_count"] == 0
    assert 0 < len(title["profile"]["sample_values"]) <= 3


def test_inspect_database_marks_pure_join_tables_as_source_candidates(engine) -> None:
    from oda.abox.inspection import inspect_database

    report = inspect_database(engine, schemas=["public"], sample_limit=2)

    playlist_track = _table(report, "playlist_track")
    assert playlist_track["source_role"] == "join_table_candidate"
    assert {fk["target_table"] for fk in playlist_track["foreign_keys"]} == {"playlist", "track"}


def test_inspect_db_cli_outputs_json_without_tbox(engine, capsys) -> None:
    dsn = engine.url.render_as_string(hide_password=False)
    exit_code = main(["inspect-db", "--abox", dsn, "--schema", "public", "--json", "--sample-limit", "2"])

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["source"] == "postgresql"
    assert _table(report, "customer")["row_count"] > 0
