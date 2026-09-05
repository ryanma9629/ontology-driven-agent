"""Tests for schema-drift detection (ADR-0005): mappings vs information_schema."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from oda.abox.backends.relational import PostgresABoxBackend
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.runtime.config import QueryConfig
from oda.tbox.drift import MappingIssue, check_executable_links, check_mapping
from oda.tbox.loader import load_tbox, parse_tbox


def test_chinook_mapping_has_no_issues(engine) -> None:
    issues = check_mapping(engine, load_tbox("examples/chinook/tbox.yaml"))
    assert issues == []


def test_missing_table_reported(engine, tmp_path) -> None:
    tbox = parse_tbox(
        {
            "object_types": {
                "Ghost": {
                    "description": "maps to a missing table",
                    "source": "missing_table",
                    "properties": {"a": {"type": "string", "description": "value"}},
                }
            }
        }
    )
    issues = check_mapping(engine, tbox)
    assert len(issues) == 1
    assert issues[0].path == "object_types.Ghost"
    assert issues[0].kind == "missing_table"


def test_missing_column_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml")
    # add a property that maps to a non-existent column
    tbox.object_types["Track"].properties["bogus"] = tbox.object_types[
        "Track"
    ].properties["name"].model_copy(update={"source": "no_such_column"})
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Track.properties.bogus" in paths


def test_missing_fk_column_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml")
    tbox.object_types["Invoice"].properties["customer_key"].source = "no_such_fk"
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Invoice.properties.customer_key" in paths


def test_jsonpath_base_column_checked(engine, tmp_path) -> None:
    tbox = parse_tbox(
        {
            "object_types": {
                "Demo": {
                    "description": "jsonb demo",
                    "source": "oda_meta_demo",
                    "key": "id",
                    "properties": {
                        "tier": {"type": "string", "source": "meta.tier", "description": "tier"},
                        "oops": {"type": "string", "source": "missing_base.tier", "description": "invalid"},
                    },
                }
            }
        }
    )
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE IF NOT EXISTS oda_meta_demo "
                "(id INT PRIMARY KEY, meta JSONB NOT NULL)"
            )
        )
    issues = check_mapping(engine, tbox)
    paths = [i.path for i in issues]
    assert "object_types.Demo.properties.oops" in paths
    assert "object_types.Demo.properties.tier" not in paths


def test_missing_join_table_reported(engine, tmp_path) -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml")
    tbox.object_types["Playlist"].links["tracks"].binding.through.join_table = "no_join_table"
    issues = check_mapping(engine, tbox)
    assert "object_types.Playlist.links.tracks" in [i.path for i in issues]


def test_executable_link_probe_reports_an_expression_mapping_that_structural_check_cannot_validate(engine) -> None:
    """A Link can have real relations yet fail only after Modeled SQL compilation."""

    class RecordingBackend:
        def __init__(self) -> None:
            self._delegate = PostgresABoxBackend(engine)
            self.compile_calls = 0
            self.execute_calls = 0

        def compile(self, validated, catalog):
            self.compile_calls += 1
            return self._delegate.compile(validated, catalog)

        def execute(self, compiled, parameters, query_config):
            self.execute_calls += 1
            return self._delegate.execute(compiled, parameters, query_config)

    tbox = load_tbox("examples/chinook/tbox.yaml")
    tbox.object_types["Playlist"].properties["playlist_id"].source = "missing_playlist_id + 0"

    assert check_mapping(engine, tbox) == []
    catalog = compile_semantic_catalog(tbox, "drift-probe")
    backend = RecordingBackend()
    issues = check_executable_links(
        backend,
        catalog,
        QueryConfig(max_rows=1, max_offset=20),
    )

    assert MappingIssue(
        "object_types.Playlist.links.tracks",
        "unexecutable_link",
        "Modeled SQL Link probe failed with schema_drift.",
    ) in issues
    assert backend.compile_calls > 0
    assert backend.execute_calls > 0


def test_v2_composite_key_and_join_columns_checked(engine) -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Order": {
                    "description": "tenant-scoped order",
                    "source": "oda_drift_orders",
                    "key": {"parts": ["tenant_id", "order_number"]},
                    "title": "order_number",
                    "properties": {
                        "tenant_id": {"type": "string", "description": "tenant"},
                        "order_number": {"type": "string", "description": "number"},
                    },
                    "links": {
                        "lines": {
                            "description": "order lines",
                            "target": "OrderLine",
                            "cardinality": "1:N",
                            "source": {
                                "pairs": [
                                    {"source_property": "tenant_id", "target_property": "tenant_id"},
                                    {"source_property": "order_number", "target_property": "order_number"},
                                ]
                            },
                        }
                    },
                },
                "OrderLine": {
                    "description": "line",
                    "source": "oda_drift_lines",
                    "key": {"parts": ["line_id"]},
                    "title": "line_id",
                    "properties": {
                        "line_id": {"type": "int", "description": "identifier"},
                        "tenant_id": {"type": "string", "description": "tenant"},
                        "order_number": {"type": "string", "description": "number"},
                    },
                },
            },
        }
    )
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE IF NOT EXISTS oda_drift_orders (tenant_id TEXT)"))
        conn.execute(sa.text("CREATE TABLE IF NOT EXISTS oda_drift_lines (line_id INT, tenant_id TEXT)"))

    issues = check_mapping(engine, tbox)
    paths = {issue.path for issue in issues}

    assert "object_types.Order" in paths
    assert "object_types.Order.properties.order_number" in paths
    assert "object_types.OrderLine.properties.order_number" in paths
