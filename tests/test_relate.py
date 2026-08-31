"""Tests for T-Box path search (relate): find link chains between concepts."""

from __future__ import annotations

import pytest

from oda.errors import OdaError
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.context.relate import relate_paths
from oda.tbox.loader import load_tbox, parse_tbox



@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook/tbox.yaml")


def test_relate_customer_to_genre(tbox) -> None:
    paths = relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Customer", "Genre")
    assert paths
    shortest = paths[0]
    concepts = [shortest[0]["from"]] + [hop["to"] for hop in shortest]
    assert concepts == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]
    assert all(hop["cardinality"] for hop in shortest)


def test_relate_bidirectional(tbox) -> None:
    # reverse direction works: Genre -> Customer via the same chain
    paths = relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Genre", "Customer")
    assert paths
    concepts = [paths[0][0]["from"]] + [hop["to"] for hop in paths[0]]
    assert concepts[0] == "Genre" and concepts[-1] == "Customer"


def test_relate_respects_depth_limit(tbox) -> None:
    # Customer->Genre needs 4 hops; a depth of 2 finds nothing
    assert relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Customer", "Genre", max_depth=2) == []


def test_relate_unknown_concept(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Nope", "Customer")
    assert exc.value.code == "unknown_concept"


def test_relate_requires_snapshot_pinned_catalog(tbox) -> None:
    with pytest.raises(OdaError, match="SemanticCatalog"):
        relate_paths(tbox, "Customer", "Genre")


def test_relate_same_concept_empty(tbox) -> None:
    assert relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Customer", "Customer") == []


def test_relate_same_concept_returns_declared_self_link(tbox) -> None:
    paths = relate_paths(compile_semantic_catalog(tbox, "snapshot"), "Employee", "Employee")

    assert paths == [[
        {
            "edge_type": "link",
            "from": "Employee",
            "from_kind": "object_type",
            "to": "Employee",
            "to_kind": "object_type",
            "link": "reports_to",
            "direction": "forward",
            "cardinality": "zero_or_one",
        },
    ], [
        {
            "edge_type": "link",
            "from": "Employee",
            "from_kind": "object_type",
            "to": "Employee",
            "to_kind": "object_type",
            "link": "direct_reports",
            "direction": "backward",
            "cardinality": "zero_or_many",
        },
    ]]


def test_relate_caps_path_count() -> None:
    mini = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "A": {
                        "description": "a",
                        "source": "a",
                        "key": {"parts": ["a_id"]},
                        "title": "a_id",
                        "properties": {"a_id": {"type": "int", "description": "Identity."}},
                    "links": {
                        "to_b": {"target": "B", "cardinality": "1:N", "source": {"via": "b_id"}, "description": ""},
                        "to_c": {"target": "C", "cardinality": "1:N", "source": {"via": "c_id"}, "description": ""},
                    },
                },
                "B": {
                        "description": "b",
                        "source": "b",
                        "key": {"parts": ["b_id"]},
                        "title": "b_id",
                        "properties": {"b_id": {"type": "int", "description": "Identity."}},
                    "links": {
                        "to_d": {"target": "D", "cardinality": "N:1", "source": {"via": "d_id"}, "description": ""},
                    },
                },
                "C": {
                        "description": "c",
                        "source": "c",
                        "key": {"parts": ["c_id"]},
                        "title": "c_id",
                        "properties": {"c_id": {"type": "int", "description": "Identity."}},
                    "links": {
                        "to_d": {"target": "D", "cardinality": "N:1", "source": {"via": "d_id"}, "description": ""},
                    },
                },
                "D": {
                    "description": "d",
                    "source": "d",
                    "key": {"parts": ["d_id"]},
                    "title": "d_id",
                    "properties": {"d_id": {"type": "int", "description": "Identity."}},
                },
            }
        }
    )
    # two shortest paths (A->B->D, A->C->D), capped at 1
    paths = relate_paths(compile_semantic_catalog(mini, "snapshot"), "A", "D", max_paths=1)
    assert len(paths) == 1


def test_relate_no_path() -> None:
    mini = parse_tbox(
        {
            "object_types": {
                "X": {"description": "x", "source": "x"},
                "Y": {"description": "y", "source": "y"},
            }
        }
    )
    assert relate_paths(compile_semantic_catalog(mini, "snapshot"), "X", "Y") == []
