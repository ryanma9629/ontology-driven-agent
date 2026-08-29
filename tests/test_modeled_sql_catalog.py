"""Tests for the snapshot-pinned Modeled SQL semantic catalog."""

from __future__ import annotations

from copy import deepcopy

import pytest

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.errors import OdaError
from oda.tbox.loader import load_tbox, parse_tbox


V4_INVOICE_CUSTOMER = {
    "version": 4,
    "object_types": {
        "Customer": {
            "description": "A customer.",
            "source": "customer",
            "key": {"parts": ["customer_id"]},
            "title": "customer_id",
            "properties": {
                "customer_id": {"type": "int", "description": "Identity."},
            },
        },
        "Invoice": {
            "description": "An invoice.",
            "source": "invoice",
            "key": {"parts": ["invoice_id"]},
            "title": "invoice_id",
            "properties": {
                "invoice_id": {"type": "int", "description": "Identity."},
                "customer_key": {
                    "type": "int",
                    "source": "customer_id",
                    "visibility": "internal",
                    "description": "Internal customer binding.",
                },
            },
            "links": {
                "customer": {
                    "target": "Customer",
                    "description": "The billed customer.",
                    "multiplicity": {
                        "targets_per_source": "zero_or_one",
                        "sources_per_target": "zero_or_many",
                    },
                    "inverse": {"name": "invoices", "description": "Customer invoices.", "aliases": ["billed invoices"]},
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
                }
            },
        },
    },
}


@pytest.fixture()
def v4_tbox():
    return parse_tbox(V4_INVOICE_CUSTOMER)


@pytest.fixture()
def chinook_tbox():
    return load_tbox("examples/chinook/tbox.yaml")


@pytest.fixture()
def condition_tbox():
    return parse_tbox(
        {
            "object_types": {
                "Invoice": {
                    "description": "An invoice.",
                    "source": "invoice",
                    "links": {
                        "customer": {
                            "target": "Customer",
                            "cardinality": "N:1",
                            "description": "The billed customer.",
                            "source": {"condition": "invoice.customer_id = customer.id"},
                        }
                    },
                },
                "Customer": {"description": "A customer.", "source": "customer"},
            }
        }
    )


def test_catalog_builds_both_v4_navigation_roles(v4_tbox) -> None:
    catalog = compile_semantic_catalog(v4_tbox, "snapshot")

    customer = catalog.navigation("Invoice", "customer")
    invoices = catalog.navigation("Customer", "invoices")

    assert customer.target_model == "Customer"
    assert not customer.is_inverse
    assert invoices.target_model == "Invoice"
    assert invoices.is_inverse
    assert invoices.description == "Customer invoices."
    assert invoices.aliases == ("billed invoices",)
    assert invoices.targets_per_source == "zero_or_many"
    assert invoices.sources_per_target == "zero_or_one"
    assert catalog.join_template("Customer", "invoices").source_keys == ("__oda_customer_id",)
    assert catalog.join_template("Customer", "invoices").target_keys == ("__oda_customer_key",)


def test_catalog_uses_source_key_for_legacy_one_to_many_via() -> None:
    catalog = compile_semantic_catalog(
        parse_tbox(
            {
                "version": 2,
                "object_types": {
                    "Customer": {
                        "description": "A customer.", "source": "customer",
                        "key": {"parts": ["customer_id"]}, "title": "customer_id",
                        "properties": {"customer_id": {"type": "uuid", "description": "Identity."}},
                        "links": {"invoices": {"target": "Invoice", "cardinality": "1:N", "inverse": "customer", "description": "Customer invoices.", "source": {"via": "customer_id"}}},
                    },
                    "Invoice": {
                        "description": "An invoice.", "source": "invoice",
                        "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                        "properties": {"invoice_id": {"type": "int", "description": "Identity."}},
                        "links": {"customer": {"target": "Customer", "cardinality": "N:1", "inverse": "invoices", "description": "The billed customer.", "source": {"via": "customer_id"}}},
                    },
                },
            }
        ),
        "snapshot",
    )

    customer_key = catalog.model("Customer").hidden[0]
    invoice_key = catalog.model("Invoice").hidden[0]
    assert customer_key.type == invoice_key.type == "uuid"
    assert catalog.join_template("Customer", "invoices").target_keys == ("__oda_customer_key",)


def test_catalog_rejects_legacy_via_with_composite_referenced_key() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["region_id", "customer_id"]}, "title": "customer_id",
                    "properties": {
                        "region_id": {"type": "int", "description": "Region."},
                        "customer_id": {"type": "uuid", "description": "Identity."},
                    },
                    "links": {"invoices": {"target": "Invoice", "cardinality": "1:N", "description": "Customer invoices.", "source": {"via": "customer_id"}}},
                },
                "Invoice": {
                    "description": "An invoice.", "source": "invoice",
                    "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                    "properties": {"invoice_id": {"type": "int", "description": "Identity."}},
                },
            },
        }
    )

    with pytest.raises(OdaError, match="composite referenced key Customer"):
        compile_semantic_catalog(tbox, "snapshot")


def test_catalog_rejects_legacy_many_to_many_via() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["customer_id"]}, "title": "customer_id",
                    "properties": {"customer_id": {"type": "uuid", "description": "Identity."}},
                    "links": {"others": {"target": "Other", "cardinality": "M:N", "description": "Unsupported legacy mapping.", "source": {"via": "other_id"}}},
                },
                "Other": {
                    "description": "Other.", "source": "other",
                    "key": {"parts": ["other_id"]}, "title": "other_id",
                    "properties": {"other_id": {"type": "int", "description": "Identity."}},
                },
            },
        }
    )

    with pytest.raises(OdaError, match="M:N via"):
        compile_semantic_catalog(tbox, "snapshot")


def test_catalog_rejects_legacy_via_with_implicit_referenced_key() -> None:
    tbox = parse_tbox(
        {
            "object_types": {
                "Invoice": {"description": "An invoice.", "source": "invoice", "links": {"customer": {"target": "Customer", "cardinality": "N:1", "description": "The customer.", "source": {"via": "customer_id"}}}},
                "Customer": {"description": "A customer.", "source": "customer"},
            }
        }
    )

    with pytest.raises(OdaError, match="implicit key.*declare"):
        compile_semantic_catalog(tbox, "snapshot")


def test_legacy_via_generates_hidden_typed_key(chinook_tbox) -> None:
    catalog = compile_semantic_catalog(chinook_tbox, "snapshot")

    invoice = catalog.model("Invoice")
    template = catalog.join_template("Invoice", "customer")

    assert "__oda_customer_key" in invoice.hidden_columns
    assert template.source_keys == ("__oda_customer_key",)
    assert template.target_keys == ("__oda_customer_id",)


def test_raw_condition_is_not_a_modeled_sql_binding(condition_tbox) -> None:
    with pytest.raises(OdaError, match="raw condition"):
        compile_semantic_catalog(condition_tbox, "snapshot")


def test_legacy_reciprocal_mappings_must_be_isomorphic() -> None:
    raw = {
        "version": 2,
        "object_types": {
            "Artist": {
                "description": "An artist.",
                "source": "artist",
                "key": {"parts": ["artist_id"]},
                "title": "artist_id",
                "properties": {"artist_id": {"type": "int", "description": "Identity."}},
                "links": {
                    "albums": {
                        "target": "Album", "cardinality": "1:N", "inverse": "artist",
                        "description": "Artist albums.", "source": {"via": "artist_id"},
                    }
                },
            },
            "Album": {
                "description": "An album.",
                "source": "album",
                "key": {"parts": ["album_id"]},
                "title": "album_id",
                "properties": {"album_id": {"type": "int", "description": "Identity."}},
                "links": {
                    "artist": {
                        "target": "Artist", "cardinality": "N:1", "inverse": "albums",
                        "description": "Album artist.", "source": {"via": "performer_id"},
                    }
                },
            },
        },
    }

    with pytest.raises(OdaError, match="incompatible reciprocal"):
        compile_semantic_catalog(parse_tbox(raw), "snapshot")


def test_catalog_keeps_repeated_target_roles_distinct(v4_tbox) -> None:
    raw = deepcopy(V4_INVOICE_CUSTOMER)
    raw["object_types"]["Invoice"]["properties"]["shipping_customer_key"] = {
        "type": "int",
        "visibility": "internal",
        "description": "Internal shipping customer binding.",
    }
    raw["object_types"]["Invoice"]["links"]["shipping_customer"] = {
        **deepcopy(raw["object_types"]["Invoice"]["links"]["customer"]),
        "description": "The shipping customer.",
        "inverse": {"name": "shipping_invoices", "description": "Shipping invoices."},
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
    }

    catalog = compile_semantic_catalog(parse_tbox(raw), "snapshot")

    assert catalog.navigation("Invoice", "customer").name == "customer"
    assert catalog.navigation("Invoice", "shipping_customer").name == "shipping_customer"
    assert catalog.navigation("Customer", "shipping_invoices").target_model == "Invoice"


def test_catalog_normalizes_composite_through_keys() -> None:
    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "User": {
                    "description": "A user.", "source": "app_user",
                    "key": {"parts": ["user_id"]}, "title": "user_id",
                    "properties": {"user_id": {"type": "int", "description": "Identity."}},
                    "links": {
                        "accounts": {
                            "target": "Account", "description": "Associated accounts.",
                            "multiplicity": {"targets_per_source": "zero_or_many", "sources_per_target": "zero_or_many"},
                            "inverse": {"name": "users", "description": "Associated users."},
                            "binding": {"through": {"join_table": "user_account", "source_columns": ["user_id"], "target_columns": ["region_id", "account_id"]}},
                        }
                    },
                },
                "Account": {
                    "description": "An account.", "source": "account",
                    "key": {"parts": ["region_id", "account_id"]}, "title": "account_id",
                    "properties": {
                        "region_id": {"type": "int", "description": "Region."},
                        "account_id": {"type": "int", "description": "Identity."},
                    },
                },
            },
        }
    )

    template = compile_semantic_catalog(tbox, "snapshot").join_template("User", "accounts")

    assert template.kind == "through"
    assert template.bridge_name == "user_account"
    assert template.source_keys == ("__oda_user_id",)
    assert template.target_keys == ("__oda_region_id", "__oda_account_id")


def test_catalog_normalizes_legacy_composite_through_keys() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "User": {
                    "description": "A user.", "source": "app_user",
                    "key": {"parts": ["tenant_id", "user_id"]}, "title": "user_id",
                    "properties": {
                        "tenant_id": {"type": "int", "description": "Tenant."},
                        "user_id": {"type": "int", "description": "Identity."},
                    },
                    "links": {"accounts": {"target": "Account", "cardinality": "M:N", "description": "Accounts.", "source": {"join_table": "user_account", "left": ["tenant_id", "user_id"], "right": ["region_id", "account_id"]}}},
                },
                "Account": {
                    "description": "An account.", "source": "account",
                    "key": {"parts": ["region_id", "account_id"]}, "title": "account_id",
                    "properties": {
                        "region_id": {"type": "int", "description": "Region."},
                        "account_id": {"type": "int", "description": "Identity."},
                    },
                },
            },
        }
    )

    template = compile_semantic_catalog(tbox, "snapshot").join_template("User", "accounts")
    assert template.bridge_source_columns == ("tenant_id", "user_id")
    assert template.bridge_target_columns == ("region_id", "account_id")


@pytest.mark.parametrize(
    ("user_key_parts", "left", "right", "match"),
    [
        (["tenant_id", "user_id"], "user_id", "region_id", "bridge source columns"),
        (["user_id"], "user_id", "account_id", "bridge target columns"),
    ],
)
def test_catalog_rejects_legacy_through_columns_with_wrong_key_arity(
    user_key_parts, left, right, match: str
) -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "User": {
                    "description": "A user.", "source": "app_user",
                    "key": {"parts": user_key_parts}, "title": "user_id",
                    "properties": {
                        "tenant_id": {"type": "int", "description": "Tenant."},
                        "user_id": {"type": "int", "description": "Identity."},
                    },
                    "links": {"accounts": {"target": "Account", "cardinality": "M:N", "description": "Accounts.", "source": {"join_table": "user_account", "left": left, "right": right}}},
                },
                "Account": {
                    "description": "An account.", "source": "account",
                    "key": {"parts": ["region_id", "account_id"]}, "title": "account_id",
                    "properties": {
                        "region_id": {"type": "int", "description": "Region."},
                        "account_id": {"type": "int", "description": "Identity."},
                    },
                },
            },
        }
    )

    with pytest.raises(OdaError, match=match):
        compile_semantic_catalog(tbox, "snapshot")


def test_catalog_collapses_legacy_direct_pair_reciprocals() -> None:
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Invoice": {
                    "description": "An invoice.", "source": "invoice",
                    "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "customer_id": {"type": "int", "description": "Customer binding."},
                    },
                    "links": {
                        "customer": {
                            "target": "Customer", "cardinality": "N:1", "inverse": "invoices",
                            "description": "The customer.",
                            "source": {"pairs": [{"source_property": "customer_id", "target_property": "customer_id"}]},
                        }
                    },
                },
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["customer_id"]}, "title": "customer_id",
                    "properties": {"customer_id": {"type": "int", "description": "Identity."}},
                    "links": {
                        "invoices": {
                            "target": "Invoice", "cardinality": "1:N", "inverse": "customer",
                            "description": "Customer invoices.",
                            "source": {"pairs": [{"source_property": "customer_id", "target_property": "customer_id"}]},
                        }
                    },
                },
            },
        }
    )

    catalog = compile_semantic_catalog(tbox, "snapshot")

    assert catalog.join_template("Invoice", "customer").source_keys == ("__oda_customer_id",)
    assert catalog.join_template("Customer", "invoices").target_keys == ("__oda_customer_id",)


def test_catalog_supports_self_referential_roles() -> None:
    raw = deepcopy(V4_INVOICE_CUSTOMER)
    raw["object_types"]["Employee"] = {
        "description": "An employee.", "source": "employee",
        "key": {"parts": ["employee_id"]}, "title": "employee_id",
        "properties": {
            "employee_id": {"type": "int", "description": "Identity."},
            "manager_id": {"type": "int", "visibility": "internal", "description": "Manager binding."},
        },
        "links": {
            "manager": {
                "target": "Employee", "description": "The manager.",
                "multiplicity": {"targets_per_source": "zero_or_one", "sources_per_target": "zero_or_many"},
                "inverse": {"name": "reports", "description": "Direct reports."},
                "binding": {"direct": {"pairs": [{"source_property": "manager_id", "target_property": "employee_id"}]}},
            }
        },
    }

    catalog = compile_semantic_catalog(parse_tbox(raw), "snapshot")

    assert catalog.navigation("Employee", "manager").target_model == "Employee"
    assert catalog.navigation("Employee", "reports").is_inverse
