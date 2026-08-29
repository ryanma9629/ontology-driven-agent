"""T-Box v4 canonical Link schema tests."""

from __future__ import annotations

from copy import deepcopy

import pytest
from pydantic import ValidationError

from oda.tbox.loader import parse_tbox
from oda.tbox.model import TBox


V4_INVOICE_CUSTOMER = {
    "version": 4,
    "object_types": {
        "Customer": {
            "description": "A customer billed for invoices.",
            "source": "customer",
            "key": {"parts": ["customer_id"]},
            "title": "customer_id",
            "properties": {
                "customer_id": {"type": "int", "description": "Stable customer identity."},
            },
        },
        "Invoice": {
            "description": "An invoice issued to a customer.",
            "source": "invoice",
            "key": {"parts": ["invoice_id"]},
            "title": "invoice_id",
            "properties": {
                "invoice_id": {"type": "int", "description": "Stable invoice identity."},
                "customer_key": {
                    "type": "int",
                    "source": "customer_id",
                    "visibility": "internal",
                    "description": "Internal binding key for the billed customer.",
                },
            },
            "links": {
                "customer": {
                    "target": "Customer",
                    "description": "The customer billed for this invoice.",
                    "multiplicity": {
                        "targets_per_source": "zero_or_one",
                        "sources_per_target": "zero_or_many",
                    },
                    "inverse": {
                        "name": "invoices",
                        "description": "Invoices billed to this customer.",
                    },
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


V4_DUPLICATE_INVERSE = deepcopy(V4_INVOICE_CUSTOMER)
V4_DUPLICATE_INVERSE["object_types"]["Invoice"]["links"]["billing_customer"] = {
    **deepcopy(V4_INVOICE_CUSTOMER["object_types"]["Invoice"]["links"]["customer"]),
    "inverse": {
        "name": "invoices",
        "description": "A duplicate generated inverse role.",
    },
}


V4_UNUSED_INTERNAL = deepcopy(V4_INVOICE_CUSTOMER)
V4_UNUSED_INTERNAL["object_types"]["Invoice"]["properties"]["stale_key"] = {
    "type": "int",
    "visibility": "internal",
    "description": "An internal mapping value that is not used by a key or link.",
}


def test_v4_link_is_declared_once_with_a_generated_inverse_role() -> None:
    tbox = TBox.model_validate(V4_INVOICE_CUSTOMER)

    link = tbox.object_types["Invoice"].links["customer"]
    assert link.inverse.name == "invoices"
    assert link.binding.direct.pairs[0].source_property == "customer_key"


def test_v4_rejects_duplicate_inverse_and_unused_internal_property() -> None:
    with pytest.raises(ValidationError, match="duplicate inverse"):
        TBox.model_validate(V4_DUPLICATE_INVERSE)
    with pytest.raises(ValidationError, match="internal.*binding or key"):
        TBox.model_validate(V4_UNUSED_INTERNAL)


def test_v4_rejects_legacy_link_fields() -> None:
    raw = deepcopy(V4_INVOICE_CUSTOMER)
    link = raw["object_types"]["Invoice"]["links"]["customer"]
    link["cardinality"] = "N:1"
    link["source"] = {"via": "customer_id"}

    with pytest.raises(ValidationError, match="version 4 links require"):
        TBox.model_validate(raw)


def test_v4_direct_pairs_must_reference_compatible_declared_properties() -> None:
    raw = deepcopy(V4_INVOICE_CUSTOMER)
    raw["object_types"]["Invoice"]["links"]["customer"]["binding"]["direct"]["pairs"][0][
        "target_property"
    ] = "unknown"

    with pytest.raises(ValidationError, match="target property.*not declared"):
        TBox.model_validate(raw)


def test_v4_internal_target_binding_property_is_valid_regardless_of_declaration_order() -> None:
    raw = deepcopy(V4_INVOICE_CUSTOMER)
    raw["object_types"]["Customer"]["properties"]["relationship_key"] = {
        "type": "int",
        "visibility": "internal",
        "description": "Internal relationship key supplied by the invoice binding.",
    }
    raw["object_types"]["Invoice"]["links"]["customer"]["binding"]["direct"]["pairs"][0][
        "target_property"
    ] = "relationship_key"

    tbox = TBox.model_validate(raw)

    assert tbox.object_types["Customer"].properties["relationship_key"].visibility == "internal"


V4_SCALAR_TO_COMPOSITE_THROUGH = {
    "version": 4,
    "object_types": {
        "User": {
            "description": "A user with a scalar identity.",
            "source": "app_user",
            "key": {"parts": ["user_id"]},
            "title": "user_id",
            "properties": {
                "user_id": {"type": "int", "description": "Stable user identity."},
            },
            "links": {
                "accounts": {
                    "target": "Account",
                    "description": "Accounts associated with this user.",
                    "multiplicity": {
                        "targets_per_source": "zero_or_many",
                        "sources_per_target": "zero_or_many",
                    },
                    "inverse": {
                        "name": "users",
                        "description": "Users associated with this account.",
                    },
                    "binding": {
                        "through": {
                            "join_table": "user_account",
                            "source_columns": ["user_id"],
                            "target_columns": ["account_region", "account_id"],
                        }
                    },
                }
            },
        },
        "Account": {
            "description": "An account identified within a region.",
            "source": "account",
            "key": {"parts": ["region_id", "account_id"]},
            "title": "account_id",
            "properties": {
                "region_id": {"type": "int", "description": "Owning region identity."},
                "account_id": {"type": "int", "description": "Stable account identity."},
            },
        },
    },
}


def test_v4_through_allows_scalar_source_and_composite_target_keys() -> None:
    tbox = TBox.model_validate(V4_SCALAR_TO_COMPOSITE_THROUGH)

    binding = tbox.object_types["User"].links["accounts"].binding.through
    assert binding.source_columns == ["user_id"]
    assert binding.target_columns == ["account_region", "account_id"]


@pytest.mark.parametrize(
    ("source_columns", "target_columns", "message"),
    [
        (["user_id", "user_scope"], ["account_region", "account_id"], "source_columns.*source key"),
        (["user_id"], ["account_region"], "target_columns.*target key"),
    ],
)
def test_v4_rejects_through_columns_that_do_not_match_each_key_arity(
    source_columns: list[str], target_columns: list[str], message: str
) -> None:
    raw = deepcopy(V4_SCALAR_TO_COMPOSITE_THROUGH)
    through = raw["object_types"]["User"]["links"]["accounts"]["binding"]["through"]
    through["source_columns"] = source_columns
    through["target_columns"] = target_columns

    with pytest.raises(ValidationError, match=message):
        TBox.model_validate(raw)


def test_strict_loader_accepts_v4_canonical_links() -> None:
    assert parse_tbox(V4_INVOICE_CUSTOMER, strict=True).version == 4
