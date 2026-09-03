"""Tests for the T-Box models and loader (SPEC §4)."""

from __future__ import annotations

from pathlib import Path

import pytest

from oda.tbox.loader import TBoxError, load_tbox, parse_tbox
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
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


def test_chinook_v4_exposes_generated_inverse_navigation_without_demo_actions() -> None:
    assert not Path("examples/chinook.yaml").exists()
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)
    catalog = compile_semantic_catalog(tbox, "chinook")

    assert tbox.version == 4
    assert tbox.object_types["Invoice"].links["customer"].inverse.name == "invoices"
    assert catalog.navigation("Customer", "invoices").is_inverse
    assert catalog.navigation("Track", "playlists").is_inverse
    assert "bump_price" in tbox.object_types["Track"].actions
    assert "apply_percent_discount" not in tbox.object_types["Invoice"].actions
    assert "top_countries_by_spend" not in tbox.object_types["Invoice"].actions
    assert "notify" not in tbox.object_types["Playlist"].actions
    assert tbox.warnings == []


def test_chinook_actions_are_ready_for_the_durable_lifecycle() -> None:
    from oda.abox.actions.sql_guard import validate_action_sql

    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)
    for object_type in tbox.object_types.values():
        for action in object_type.actions.values():
            if action.effect != "sql":
                continue
            assert action.sql is not None
            validate_action_sql(
                action.sql.statement or action.sql.procedure or "",
                write=action.sql.write,
                procedure=action.sql.procedure is not None,
            )
            if action.sql.write:
                assert action.sql.inspection_statement
                validate_action_sql(action.sql.inspection_statement, write=False)

    assert tbox.object_types["Track"].actions["rename"].outputs["name"].required
    assert tbox.object_types["Track"].actions["set_unit_price"].outputs["unit_price"].required
    assert tbox.object_types["Customer"].actions["update_email"].outputs["email"].required
    assert tbox.object_types["Customer"].actions["lookup_invoices"].outputs["invoices"].type == "json"


def test_chinook_v4_link_multiplicity_matches_required_and_optional_foreign_keys() -> None:
    """Required Chinook FKs must not be modeled as nullable relationships."""
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)

    required_links = (
        ("Album", "artist"),
        ("Track", "media_type"),
        ("Invoice", "customer"),
    )
    for object_type, link_name in required_links:
        assert (
            tbox.object_types[object_type].links[link_name].multiplicity.targets_per_source
            == "exactly_one"
        )

    # Chinook permits tracks without album or genre rows, an employee without
    # a manager, and a customer without a support representative.
    optional_links = (
        ("Track", "album"),
        ("Track", "genre"),
        ("Employee", "reports_to"),
        ("Customer", "support_rep"),
    )
    for object_type, link_name in optional_links:
        assert (
            tbox.object_types[object_type].links[link_name].multiplicity.targets_per_source
            == "zero_or_one"
        )


def test_example_file_is_strict_valid() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)
    assert tbox.version == 4
    assert "high_value_invoice" in tbox.rules


def test_chinook_tbox_uses_chinook_schema_sources() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)

    assert all(
        object_type.source.startswith("chinook.")
        for object_type in tbox.object_types.values()
    )
    join_tables = [
        link.binding.through.join_table
        for object_type in tbox.object_types.values()
        for link in object_type.links.values()
        if link.binding is not None and link.binding.through is not None
    ]
    assert join_tables
    assert all(join_table.startswith("chinook.") for join_table in join_tables)


def test_strict_requires_version_2_contract() -> None:
    with pytest.raises(TBoxError) as exc:
        parse_tbox(VALID, strict=True)

    assert any("strict mode requires version: 2" in error for error in exc.value.errors)


def test_strict_accepts_version_3_contract() -> None:
    raw = {
        "version": 3,
        "object_types": {
            "Order": {
                "description": "An order.",
                "source": "orders",
                "properties": {
                    "order_id": {"type": "int", "description": "Stable identity."},
                    "number": {"type": "string", "description": "Display number."},
                },
                "key": {"parts": ["order_id"]},
                "title": "number",
            }
        },
    }

    assert parse_tbox(raw, strict=True).version == 3


def test_strict_requires_declared_object_domains() -> None:
    raw = {
        "version": 2,
        "domains": {"sales": "Sales domain."},
        "object_types": {
            "Order": {
                "description": "An order.",
                "domain": "billing",
                "source": "orders",
                "properties": {
                    "order_id": {"type": "int", "description": "Stable identity."},
                    "number": {"type": "string", "description": "Display number."},
                },
                "key": {"parts": ["order_id"]},
                "title": "number",
            }
        },
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw, strict=True)

    assert any("domain 'billing' is not declared" in error for error in exc.value.errors)


def test_strict_requires_write_actions_to_declare_idempotency() -> None:
    raw = {
        "version": 2,
        "object_types": {
            "Order": {
                "description": "An order.",
                "source": "orders",
                "properties": {
                    "order_id": {"type": "int", "description": "Stable identity."},
                    "number": {"type": "string", "description": "Display number."},
                },
                "key": {"parts": ["order_id"]},
                "title": "number",
                "actions": {
                    "cancel": {
                        "description": "Cancel this order.",
                        "effect": "sql",
                        "sql": {
                            "write": True,
                            "statement": "UPDATE orders SET cancelled = true WHERE order_id = :id",
                        },
                    }
                },
            }
        },
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw, strict=True)

    assert any("actions.cancel: write actions must declare idempotent" in error for error in exc.value.errors)


def test_missing_object_type_description() -> None:
    raw = {"object_types": {"Order": {"source": "orders"}}}
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("description" in e for e in exc.value.errors)


def test_property_description_is_required() -> None:
    """A missing Property description would leave agent context ungrounded."""
    raw = {
        "object_types": {
            "Order": {
                "description": "An order.",
                "source": "orders",
                "properties": {"amount": {"type": "decimal"}},
            }
        }
    }
    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)
    assert any("amount.description" in error for error in exc.value.errors)


def test_v2_key_title_and_enum_values_reference_described_properties() -> None:
    raw = {
        "version": 2,
        "object_types": {
            "Order": {
                "description": "An order.",
                "source": "orders",
                "properties": {
                    "tenant_id": {"type": "uuid", "description": "Owning tenant."},
                    "order_number": {"type": "string", "description": "Business number."},
                    "status": {
                        "type": "enum",
                        "description": "Current lifecycle state.",
                        "values": {
                            "pending": {
                                "description": "Accepted but not yet paid.",
                                "aliases": ["awaiting_payment"],
                            },
                            "paid": {"description": "Payment accepted."},
                        },
                    },
                },
                "key": {"parts": ["tenant_id", "order_number"]},
                "title": "order_number",
            }
        },
    }
    order = parse_tbox(raw).object_types["Order"]
    assert order.key.parts == ["tenant_id", "order_number"]
    assert order.title == "order_number"
    assert order.properties["status"].values[0].value == "pending"
    assert order.properties["status"].values[0].aliases == ["awaiting_payment"]


def test_v2_link_pairs_reference_compatible_properties() -> None:
    raw = {
        "version": 2,
        "object_types": {
            "Customer": {
                "description": "A buyer.",
                "source": "customers",
                "properties": {
                    "tenant_id": {"type": "uuid", "description": "Tenant."},
                    "customer_number": {"type": "string", "description": "Business number."},
                    "name": {"type": "string", "description": "Display name."},
                },
                "key": {"parts": ["tenant_id", "customer_number"]},
                "title": "name",
            },
            "Order": {
                "description": "An order.",
                "source": "orders",
                "properties": {
                    "tenant_id": {"type": "uuid", "description": "Tenant."},
                    "customer_number": {"type": "string", "description": "Buyer number."},
                    "order_number": {"type": "string", "description": "Business number."},
                },
                "key": {"parts": ["tenant_id", "order_number"]},
                "title": "order_number",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "description": "Buyer that placed the order.",
                        "source": {
                            "pairs": [
                                {"source_property": "tenant_id", "target_property": "tenant_id"},
                                {
                                    "source_property": "customer_number",
                                    "target_property": "customer_number",
                                },
                            ]
                        },
                    }
                },
            },
        },
    }
    link = parse_tbox(raw).object_types["Order"].links["customer"]
    assert [pair.target_property for pair in link.source.pairs] == ["tenant_id", "customer_number"]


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
                "properties": {"status": {"type": "enum", "description": "Status."}},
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


def test_bidirectional_links_require_reciprocal_target_name_and_cardinality() -> None:
    raw = {
        "object_types": {
            "Customer": {
                "description": "c",
                "source": "customers",
                "links": {
                    "orders": {
                        "target": "Order",
                        "cardinality": "1:N",
                        "source": {"via": "customer_id"},
                        "description": "Orders placed by this customer.",
                        "inverse": "customer",
                    }
                },
            },
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer that placed this order.",
                        "inverse": "orders",
                    }
                },
            },
        }
    }

    assert parse_tbox(raw).object_types["Order"].links["customer"].inverse == "orders"


def test_inverse_link_must_target_its_declaring_object() -> None:
    raw = {
        "object_types": {
            "Customer": {
                "description": "c",
                "source": "customers",
                "links": {
                    "orders": {
                        "target": "Invoice",
                        "cardinality": "1:N",
                        "source": {"via": "customer_id"},
                        "description": "Invoices for this customer.",
                        "inverse": "customer",
                    }
                },
            },
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer that placed this order.",
                        "inverse": "orders",
                    }
                },
            },
            "Invoice": {"description": "i", "source": "invoices"},
        }
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)

    assert any("inverse link Customer.orders targets 'Invoice', expected 'Order'" in error for error in exc.value.errors)


def test_inverse_link_must_name_its_declaring_link() -> None:
    raw = {
        "object_types": {
            "Customer": {
                "description": "c",
                "source": "customers",
                "links": {
                    "orders": {
                        "target": "Order",
                        "cardinality": "1:N",
                        "source": {"via": "customer_id"},
                        "description": "Orders placed by this customer.",
                        "inverse": "purchases",
                    }
                },
            },
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer that placed this order.",
                        "inverse": "orders",
                    },
                    "purchases": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer purchase records.",
                    },
                },
            },
        }
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)

    assert any("inverse link Order.purchases must declare inverse 'orders'" in error for error in exc.value.errors)


def test_inverse_link_must_have_reciprocal_cardinality() -> None:
    raw = {
        "object_types": {
            "Customer": {
                "description": "c",
                "source": "customers",
                "links": {
                    "orders": {
                        "target": "Order",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Orders placed by this customer.",
                        "inverse": "customer",
                    }
                },
            },
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer that placed this order.",
                        "inverse": "orders",
                    }
                },
            },
        }
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)

    assert any("inverse link Customer.orders has cardinality 'N:1', expected '1:N'" in error for error in exc.value.errors)


def test_inverse_validation_does_not_mask_malformed_target_links() -> None:
    raw = {
        "object_types": {
            "Customer": {"description": "c", "source": "customers", "links": "customer"},
            "Order": {
                "description": "o",
                "source": "orders",
                "links": {
                    "customer": {
                        "target": "Customer",
                        "cardinality": "N:1",
                        "source": {"via": "customer_id"},
                        "description": "Customer that placed this order.",
                        "inverse": "customer",
                    }
                },
            },
        }
    }

    with pytest.raises(TBoxError) as exc:
        parse_tbox(raw)

    assert any("Customer.links" in error for error in exc.value.errors)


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
                "properties": {"totalAmount": {"type": "decimal", "description": "Amount."}},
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


def test_v2_requires_property_key_and_title() -> None:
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


def test_warnings_for_undeclared_domain() -> None:
    raw = {
        "object_types": {
            "Order": {
                "description": "x",
                "domain": "sales",
                "source": "orders",
                "properties": {"amount": {"type": "decimal", "description": "Amount."}},
            }
        }
    }
    tbox = parse_tbox(raw)
    assert tbox.warnings
    assert any("domain 'sales'" in w for w in tbox.warnings)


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
