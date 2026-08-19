"""Tests for schema-drift detection (ADR-0005): mappings vs information_schema."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ontoda.drift import MappingIssue, check_mapping
from ontoda.tbox.loader import load_tbox, parse_tbox


def test_chinook_mapping_has_no_issues(engine) -> None:
    issues = check_mapping(engine, load_tbox("examples/chinook.yaml"))
    assert issues == []


def test_missing_table_reported(engine, tmp_path) -> None:
    tbox = parse_tbox(
        {
            "object_types": {
                "Ghost": {
                    "description": "maps to a missing table",
                    "source": "missing_table",
                    "properties": {"a": {"type": "string"}},
                }
            }
        }
    )
    issues = check_mapping(engine, tbox)
    assert len(issues) == 1
    assert issues[0].path == "object_types.Ghost"
    assert issues[0].kind == "missing_table"


def test_missing_column_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook.yaml")
    # add a property that maps to a non-existent column
    tbox.object_types["Track"].properties["bogus"] = tbox.object_types[
        "Track"
    ].properties["name"].model_copy(update={"source": "no_such_column"})
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Track.properties.bogus" in paths


def test_missing_fk_column_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook.yaml")
    tbox.object_types["Invoice"].links["customer"].source.via = "no_such_fk"
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Invoice.links.customer" in paths


def test_jsonpath_base_column_checked(engine, tmp_path) -> None:
    tbox = parse_tbox(
        {
            "object_types": {
                "Demo": {
                    "description": "jsonb demo",
                    "source": "ontoda_meta_demo",
                    "key": "id",
                    "properties": {
                        "tier": {"type": "string", "source": "meta.tier"},
                        "oops": {"type": "string", "source": "missing_base.tier"},
                    },
                }
            }
        }
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE IF NOT EXISTS ontoda_meta_demo "
                "(id INT PRIMARY KEY, meta JSONB NOT NULL)"
            )
        )
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Demo.properties.oops" in paths
    assert "object_types.Demo.properties.tier" not in paths


def test_missing_join_table_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook.yaml")
    tbox.object_types["Playlist"].links["tracks"].source.join_table = "no_join_table"
    issues = check_mapping(engine, tbox)
    assert "object_types.Playlist.links.tracks" in [i.path for i in issues]
