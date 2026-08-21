"""Tests for the T-Box models and loader (SPEC §4)."""

from __future__ import annotations

import pytest

from oda.tbox.loader import TBoxError, load_tbox, parse_tbox
from oda.tbox.model import TBox

VALID = {
    "version": 1,
    "object_types": {
        "Customer": {
            "description": "A buyer who places orders.",
            "source": "customers",
            "properties": {
                "name": {"type": "string", "description": "Display name."},
            },
        },
        "Order": {
            "description": "A request for goods.",
            "source": "orders",
            "key": "id",
            "links": {
                "customer": {
                    "target": "Customer",
                    "cardinality": "N:1",
                    "source": {"via": "customer_id"},
                    "description": "Who placed this order.",
                },
            },
            "actions": {
                "cancel": {
                    "description": "Cancel the order.",
                    "effect": "sql",
                    "sql": {"write": True, "statement": "UPDATE orders SET status='cancelled' WHERE id=:id"},
                },
            },
        },
    },
}


def test_minimal_valid() -> None:
    tbox = parse_tbox(VALID)
    assert tbox.version == 1
    assert set(tbox.object_types) == {"Customer", "Order"}
    assert tbox.object_types["Order"].links["customer"].inverse is None


def test_example_file_is_valid() -> None:
    tbox = load_tbox("examples/chinook.yaml")
    assert tbox.object_types["Invoice"].actions["apply_percent_discount"].effect == "sql"
    assert tbox.object_types["Track"].links["album"].target == "Album"
    assert tbox.warnings == []


def test_missing_object_type_description() -> None:
    raw = {"object_types": {"Order": {"source": "orders"}}}
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("description" in e for e in exc.value.errors)


def test_unknown_field_rejected() -> None:
    raw = {"object_types": {"Order": {"description": "x", "source": "orders", "tablle": "typo"}}}
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("tablle" in e for e in exc.value.errors)


def test_bad_scalar_type() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "properties": {"amount": {"type": "money"}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("amount" in e and "type" in e for e in exc.value.errors)


def test_enum_requires_values() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "properties": {"status": {"type": "enum"}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("enum" in e for e in exc.value.errors)


def test_unknown_link_target() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Missing",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "who",
                    }
                },
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("Missing" in e for e in exc.value.errors)


def test_bad_inverse() -> None:
    raw = {
        "object_types": {
            "Customer": {"description": "c", "source": "customers"},
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "who",
                        "inverse": "nope",
                    }
                },
            },
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("inverse" in e for e in exc.value.errors)


def test_pascalcase_object_type_enforced() -> None:
    raw = {"object_types": {"order": {"description": "x", "source": "orders"}}}
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("PascalCase" in e for e in exc.value.errors)


def test_snake_case_names_enforced() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "properties": {"totalAmount": {"type": "decimal"}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("snake_case" in e for e in exc.value.errors)


def test_sql_action_requires_statement_or_procedure() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "actions": {"cancel": {"description": "d", "effect": "sql", "sql": {"write": True}}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("statement" in e or "procedure" in e for e in exc.value.errors)


def test_http_effect_requires_http_config() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "actions": {"sync": {"description": "d", "effect": "http"}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("http" in e for e in exc.value.errors)


def test_version_must_be_1() -> None:
    raw = {"version": 2, "object_types": {"Order": {"description": "x", "source": "orders"}}}
    with pytest.raises(TBoxError):
        parse_tbox(raw)


def test_link_source_exactly_one_form() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "1:N",
                        "source": {"via": "a", "condition": "1=1"},
                        "description": "d",
                    }
                },
            }
        }
    }
    with pytest.raises(TBoxError):
        parse_tbox(raw)


def test_warnings_for_missing_property_description_and_domain() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "domain": "sales",
                "source": "orders",
                "properties": {"amount": {"type": "decimal"}},
            }
        }
    }
    tbox = parse_tbox(raw)
    assert tbox.warnings
    assert any("domain 'sales'" in w for w in tbox.warnings)
    assert any("amount" in w for w in tbox.warnings)


def test_mixed_field_and_semantic_errors_reported_together() -> None:
    """Cross-reference errors must not be hidden by field-level errors."""
    raw = {
        "object_types": {
            "order": {"description": "x", "source": "orders"},  # PascalCase violation
            "Order": {
                "description": "y",
                "source": "orders",
                "properties": {"amount": {"type": "money"}},  # bad scalar type
                "links": {
                    "cust": {  # missing description + unknown target
                        "target": "Customer",
                        "cardinality": "1:N",
                        "source": {"via": "cid"},
                    },
                },
            },
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    joined = "\n".join(exc.value.errors)
    assert "must be PascalCase" in joined
    assert "unknown target object type 'Customer'" in joined
    assert "amount.type" in joined
    assert "links.cust.description" in joined


def test_only_semantic_errors_reported_once() -> None:
    """A file whose only problems are cross-reference issues gets them exactly once."""
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "who",
                    }
                },
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert exc.value.errors == [
        "object_types.Order.links.customer: unknown target object type 'Customer'"
    ]


def test_yaml_parse_error_reports_line(tmp_path) -> None:
    p = tmp_path / "bad.yaml"
    p.write_text("object_types:\n  Order:\n   description: [unclosed\n", encoding="utf-8")
    with pytest.raises(TBoxError) as exc:
        load_tbox(p)
    assert "line" in str(exc.value)


def test_missing_file(tmp_path) -> None:
    with pytest.raises(TBoxError) as exc:
        load_tbox(tmp_path / "nope.yaml")
    assert "cannot read" in str(exc.value)
