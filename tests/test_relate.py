"""Tests for T-Box path search (relate): find link chains between concepts."""

from __future__ import annotations

import pytest

from oda.errors import OdaError
from oda.context.relate import relate_paths
from oda.tbox.loader import load_tbox, parse_tbox


def _rule_tbox():
    return parse_tbox(
        {
            "version": 3,
            "object_types": {
                "Customer": {
                    "description": "Customer.", "source": "customers",
                    "key": {"parts": ["id"]}, "title": "id",
                    "properties": {"id": {"type": "int", "description": "Identity."}},
                },
                "Invoice": {
                    "description": "Invoice.", "source": "invoices",
                    "key": {"parts": ["id"]}, "title": "id",
                    "properties": {"id": {"type": "int", "description": "Identity."}},
                },
            },
            "rules": {
                "EligibleCustomer": {
                    "display_name": "Eligible customer", "description": "Eligibility.",
                    "subject": "Customer", "statement": "Customer is eligible.",
                    "uses": {"object_types": ["Invoice"], "rules": ["InvoicePaid"]},
                    "outcome": {"name": "eligible", "description": "Eligible."},
                },
                "InvoicePaid": {
                    "display_name": "Invoice paid", "description": "Payment.",
                    "subject": "Invoice", "statement": "Invoice is paid.",
                    "outcome": {"name": "paid", "description": "Paid."},
                },
            },
        }
    )


@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook/tbox.yaml")


def test_relate_customer_to_genre(tbox) -> None:
    paths = relate_paths(tbox, "Customer", "Genre")
    assert paths
    shortest = paths[0]
    concepts = [shortest[0]["from"]] + [hop["to"] for hop in shortest]
    assert concepts == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]
    assert all(hop["cardinality"] for hop in shortest)


def test_relate_bidirectional(tbox) -> None:
    # reverse direction works: Genre -> Customer via the same chain
    paths = relate_paths(tbox, "Genre", "Customer")
    assert paths
    concepts = [paths[0][0]["from"]] + [hop["to"] for hop in paths[0]]
    assert concepts[0] == "Genre" and concepts[-1] == "Customer"


def test_relate_respects_depth_limit(tbox) -> None:
    # Customer->Genre needs 4 hops; a depth of 2 finds nothing
    assert relate_paths(tbox, "Customer", "Genre", max_depth=2) == []


def test_relate_unknown_concept(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        relate_paths(tbox, "Nope", "Customer")
    assert exc.value.code == "unknown_concept"


def test_relate_same_concept_empty(tbox) -> None:
    assert relate_paths(tbox, "Customer", "Customer") == []


def test_relate_caps_path_count() -> None:
    mini = parse_tbox(
        {
            "object_types": {
                "A": {
                    "description": "a",
                    "source": "a",
                    "links": {
                        "to_b": {"target": "B", "cardinality": "1:N", "source": {"via": "b_id"}, "description": ""},
                        "to_c": {"target": "C", "cardinality": "1:N", "source": {"via": "c_id"}, "description": ""},
                    },
                },
                "B": {
                    "description": "b",
                    "source": "b",
                    "links": {
                        "to_d": {"target": "D", "cardinality": "N:1", "source": {"via": "d_id"}, "description": ""},
                    },
                },
                "C": {
                    "description": "c",
                    "source": "c",
                    "links": {
                        "to_d": {"target": "D", "cardinality": "N:1", "source": {"via": "d_id"}, "description": ""},
                    },
                },
                "D": {"description": "d", "source": "d"},
            }
        }
    )
    # two shortest paths (A->B->D, A->C->D), capped at 1
    paths = relate_paths(mini, "A", "D", max_paths=1)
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
    assert relate_paths(mini, "X", "Y") == []


def test_relate_rules_expose_typed_dependency_edges() -> None:
    paths = relate_paths(
        _rule_tbox(), "EligibleCustomer", "InvoicePaid", kind_start="rule", kind_goal="rule"
    )

    assert paths[0] == [{
        "edge_type": "uses_rule", "from": "EligibleCustomer", "from_kind": "rule",
        "to": "InvoicePaid", "to_kind": "rule", "direction": "forward",
    }]


def test_relate_rule_to_object_returns_typed_nodes() -> None:
    paths = relate_paths(
        _rule_tbox(), "EligibleCustomer", "Invoice", kind_start="rule", kind_goal="object_type"
    )

    assert paths[0] == [{
        "edge_type": "uses_object", "from": "EligibleCustomer", "from_kind": "rule",
        "to": "Invoice", "to_kind": "object_type", "direction": "forward",
    }]
    subject_path = relate_paths(
        _rule_tbox(), "EligibleCustomer", "Customer", kind_start="rule", kind_goal="object_type"
    )
    assert subject_path[0][0]["edge_type"] == "subject"
