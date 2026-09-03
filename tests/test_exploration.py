"""Exploration operations execute fixed queries through semantic Models."""

from __future__ import annotations

from decimal import Decimal
import json

import pytest
import sqlalchemy as sa

from oda.errors import OdaError
from oda.abox.modeled_sql.execute import ExecutedModeledQuery
from oda.application.service import OdaService
from oda.tbox.loader import parse_tbox


def _service() -> OdaService:
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE customer (customer_id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(
            sa.text("CREATE TABLE invoice (invoice_id INTEGER PRIMARY KEY, customer_id INTEGER, total NUMERIC)")
        )
        connection.execute(sa.text("INSERT INTO customer (customer_id, name) VALUES (1, 'Ada')"))
        connection.execute(
            sa.text("INSERT INTO invoice (invoice_id, customer_id, total) VALUES (10, 1, 12.50), (11, 1, 8.00)")
        )
    tbox = parse_tbox(
        {
            "version": 3,
            "object_types": {
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["customer_id"]}, "title": "name",
                    "properties": {
                        "customer_id": {"type": "int", "description": "Identity."},
                        "name": {"type": "string", "description": "Name."},
                    },
                    "links": {"invoices": {
                        "target": "Invoice", "cardinality": "1:N", "inverse": "customer",
                        "description": "Customer invoices.", "source": {"via": "customer_id"},
                    }},
                },
                "Invoice": {
                    "description": "An invoice.", "source": "invoice",
                    "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "total": {"type": "decimal", "description": "Total."},
                    },
                    "links": {"customer": {
                        "target": "Customer", "cardinality": "N:1", "inverse": "invoices",
                        "description": "Billed customer.", "source": {"via": "customer_id"},
                    }},
                },
            },
        }
    )
    return OdaService(tbox, engine)


def test_sample_projects_only_public_modeled_columns() -> None:
    """A sample must not bypass the catalog or expose generated key bindings."""
    result = _service().sample("Invoice", 2)

    assert result["items"] == [
        {"invoice_id": 10, "total": Decimal("12.5000000000")},
        {"invoice_id": 11, "total": Decimal("8.0000000000")},
    ]
    assert all(not key.startswith("__oda_") for key in result["items"][0])


def test_stats_and_link_values_execute_as_modeled_sql() -> None:
    """Removing catalog navigation must break both aggregate and link exploration."""
    service = _service()

    stats = service.profile_property_stats("Invoice", "total")
    values = service.profile_property_values("Invoice", "customer.name")

    assert stats["rows"] == 2
    assert stats["distinct"] == 2
    assert values["values"] == [{"value": "Ada", "count": 2}]


def test_inspect_rejects_a_link_as_a_property_with_a_public_repair() -> None:
    """Exploration must distinguish a Link from an inspectable Property."""
    with pytest.raises(OdaError) as error:
        _service().profile_property_stats("Invoice", "customer")

    assert error.value.code == "unknown_concept"
    assert error.value.details == {"repair_class": "public_property_required"}
    assert error.value.message == "Invoice.customer is a Link, not a public Property."
    assert error.value.hint == (
        "Use get_ontology_entity to inspect Invoice Links, then use query_abox with "
        "invoice_alias.customer = customer_alias."
    )


def _v4_service() -> OdaService:
    """A v4 fixture with intentionally distinctive physical mapping values."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE physical_items (private_id INTEGER PRIMARY KEY, private_label TEXT, owner_fk INTEGER)"))
        connection.execute(sa.text("CREATE TABLE physical_owners (owner_pk INTEGER PRIMARY KEY, owner_name TEXT)"))
        connection.execute(sa.text("INSERT INTO physical_owners (owner_pk, owner_name) VALUES (1, 'Ada')"))
        connection.execute(
            sa.text("INSERT INTO physical_items (private_id, private_label, owner_fk) VALUES (1, 'shown', 1), (2, NULL, NULL), (3, NULL, NULL)")
        )
    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "Owner": {
                    "description": "An owner.", "source": "physical_owners",
                    "key": {"parts": ["id"]}, "title": "name",
                    "properties": {
                        "id": {"type": "int", "source": "owner_pk", "visibility": "internal", "description": "Owner identity."},
                        "name": {"type": "string", "source": "owner_name", "description": "Owner name."},
                    },
                },
                "Item": {
                    "description": "An item.", "source": "physical_items",
                    "key": {"parts": ["id"]}, "title": "label",
                    "properties": {
                        "id": {"type": "int", "source": "private_id", "visibility": "internal", "description": "Item identity."},
                        "label": {"type": "string", "source": "private_label", "description": "Item label."},
                        "owner_key": {"type": "int", "source": "owner_fk", "visibility": "internal", "description": "Owner binding."},
                    },
                    "links": {
                        "owner": {
                            "target": "Owner", "description": "The item's owner.",
                            "multiplicity": {"targets_per_source": "zero_or_one", "sources_per_target": "zero_or_many"},
                            "inverse": {"name": "items", "description": "Items owned."},
                            "binding": {"direct": {"pairs": [{"source_property": "owner_key", "target_property": "id"}]}},
                        }
                    },
                    "actions": {
                        "archive": {
                            "description": "Archive an item.", "effect": "sql", "idempotent": True,
                            "sql": {"statement": "UPDATE physical_items SET private_label = NULL", "write": True},
                        }
                    },
                },
            },
        }
    )
    return OdaService(tbox, engine)


def test_expand_returns_only_semantic_metadata() -> None:
    """Removing the explicit DTO must expose the authoring-model mappings again."""
    expansion = _v4_service().expand("Item")["concept"]
    serialized = json.dumps(expansion, sort_keys=True)

    for physical_mapping in (
        "physical_items", "private_id", "private_label", "owner_fk", "physical_owners",
        "owner_pk", "owner_name", "UPDATE physical_items",
    ):
        assert physical_mapping not in serialized
    assert expansion["properties"] == {
        "label": {
            "type": "string",
            "description": "Item label.",
            "capabilities": {
                "query": ["select", "filter", "group"],
                "inspect": ["sample", "stats", "values"],
            },
        }
    }
    assert expansion["links"]["owner"]["target"] == "Owner"
    assert expansion["actions"]["archive"] == {
        "description": "Archive an item.", "inputs": {}, "outputs": {}, "effect": "sql", "idempotent": True,
        "aliases": [], "mutability": "write", "modes": ["preview", "execute", "status"],
        "preview_configured": False,
        "preview_semantics": "Read-only inspection; availability is reported per invocation, never simulated writes.",
        "input_schema": {"type": "object", "additionalProperties": False, "properties": {}, "required": []},
        "output_schema": {"type": "object", "additionalProperties": False, "properties": {}, "required": []},
    }


def test_expand_declares_public_property_query_and_inspection_capabilities() -> None:
    """Expression properties must advertise that values enumeration is unavailable."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE private_tracks (track_pk INTEGER PRIMARY KEY, raw_price NUMERIC)"))
        connection.execute(sa.text("INSERT INTO private_tracks (track_pk, raw_price) VALUES (1, 0), (2, 0.99)"))
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {
            "Track": {
                "description": "A track.", "source": "private_tracks",
                "key": {"parts": ["id"]}, "title": "id",
                "properties": {
                    "id": {"type": "int", "source": "track_pk", "visibility": "internal", "description": "Identity."},
                    "price": {"type": "decimal", "source": "raw_price", "description": "Listed price."},
                    "is_free": {"type": "boolean", "source": "raw_price = 0", "description": "Whether price is zero."},
                },
            }
        },
    }), engine)

    properties = service.expand("Track")["concept"]["properties"]

    assert properties["price"]["capabilities"] == {
        "query": ["select", "filter", "group", "aggregate"],
        "inspect": ["sample", "stats", "values"],
    }
    assert properties["is_free"]["capabilities"] == {
        "query": ["select", "filter", "group"],
        "inspect": ["sample", "stats"],
    }
    serialized = json.dumps(properties, sort_keys=True)
    assert "private_tracks" not in serialized
    assert "raw_price" not in serialized


def test_values_rejection_for_expression_property_has_a_targeted_repair_class() -> None:
    """The agent must learn to use stats/sample instead of retrying values enumeration."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE private_tracks (track_pk INTEGER PRIMARY KEY, raw_price NUMERIC)"))
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {
            "Track": {
                "description": "A track.", "source": "private_tracks",
                "key": {"parts": ["id"]}, "title": "id",
                "properties": {
                    "id": {"type": "int", "source": "track_pk", "visibility": "internal", "description": "Identity."},
                    "is_free": {"type": "boolean", "source": "raw_price = 0", "description": "Whether price is zero."},
                },
            }
        },
    }), engine)

    with pytest.raises(OdaError) as raised:
        service.profile_property_values("Track", "is_free")

    assert raised.value.details == {"repair_class": "expression_property_values_unsupported"}
    assert "stats or sample" in (raised.value.hint or "")


def test_public_discovery_excludes_internal_properties() -> None:
    """Internal key and binding Properties are never agent discovery vocabulary."""
    service = _v4_service()

    assert service.find_properties("id") == {"concepts": []}
    assert service.find_properties("owner_key") == {"concepts": []}
    card = service._recall._card(service.tbox, "object_type", "Item", 1.0)
    assert card.payload["properties"] == {"label": "string"}
    assert "owner_key" not in service._recall._blob("Item", service.tbox.object_types["Item"], "object_type")


def test_legacy_expand_hides_via_mapping_and_still_navigates() -> None:
    """A legacy FK is trusted for rewrite but never becomes public metadata."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE private_item_table_917 (id INTEGER PRIMARY KEY, label TEXT, raw_fk_9381 INTEGER)"))
        connection.execute(sa.text("CREATE TABLE private_owner_table_829 (id INTEGER PRIMARY KEY, name TEXT)"))
        connection.execute(sa.text("INSERT INTO private_owner_table_829 (id, name) VALUES (1, 'Ada')"))
        connection.execute(sa.text("INSERT INTO private_item_table_917 (id, label, raw_fk_9381) VALUES (10, 'shown', 1)"))
    service = OdaService(parse_tbox({
        "version": 3,
        "object_types": {
            "Owner": {
                "description": "An owner.", "source": "private_owner_table_829", "key": {"parts": ["id"]}, "title": "name",
                "properties": {"id": {"type": "int", "description": "Identity."}, "name": {"type": "string", "description": "Name."}},
            },
            "Item": {
                "description": "An item.", "source": "private_item_table_917", "key": {"parts": ["id"]}, "title": "label",
                "properties": {"id": {"type": "int", "description": "Identity."}, "label": {"type": "string", "description": "Label."}},
                "links": {"owner": {"target": "Owner", "cardinality": "N:1", "description": "The owner.", "source": {"via": "raw_fk_9381"}}},
            },
        },
    }), engine)

    serialized = json.dumps(service.expand("Item"), sort_keys=True)

    for physical_mapping in ("private_item_table_917", "private_owner_table_829", "raw_fk_9381"):
        assert physical_mapping not in serialized
    assert service.profile_property_values("Item", "owner.name")["values"] == [{"value": "Ada", "count": 1}]


def test_values_count_nullable_root_property_rows() -> None:
    """Grouping a NULL property must count root rows rather than non-NULL values."""
    values = _v4_service().profile_property_values("Item", "label")["values"]

    assert values == [{"value": None, "count": 2}, {"value": "shown", "count": 1}]


def test_values_count_unmatched_optional_direct_link_rows() -> None:
    """An optional direct Link retains unmatched roots in the NULL value bucket."""
    values = _v4_service().profile_property_values("Item", "owner.name")["values"]

    assert values == [{"value": None, "count": 2}, {"value": "Ada", "count": 1}]


def test_stats_count_all_rows_when_public_columns_are_nullable() -> None:
    """Replacing COUNT(1) with a public field would undercount internal-key Models."""
    stats = _v4_service().profile_property_stats("Item", "label")

    assert stats["rows"] == 3
    assert stats["non_null"] == 1
    assert stats["null_rate"] == 0.6667


def test_optional_direct_link_stats_preserve_root_rows() -> None:
    """Changing LEFT JOIN back to JOIN would discard the Item without an owner."""
    stats = _v4_service().profile_property_stats("Item", "owner.name")

    assert stats["rows"] == 3
    assert stats["non_null"] == 1
    assert stats["null_rate"] == 0.6667


@pytest.mark.parametrize(
    "expression",
    (
        "COUNT(DISTINCT i.__oda_id)",
        "COUNT(DISTINCT (i.__oda_id))",
    ),
)
def test_public_query_rejects_hidden_root_key_count_variants(expression: str) -> None:
    """Exploration-only root keys must not become a public query escape hatch."""
    with pytest.raises(OdaError, match="internal semantic key"):
        _v4_service().query(f"SELECT {expression} AS leaked FROM Item AS i", {}, digest=False)


def test_optional_through_link_stats_preserve_root_rows() -> None:
    """Both hops of an optional through Link must retain an unmatched root row."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE physical_users (user_pk INTEGER PRIMARY KEY, label TEXT)"))
        connection.execute(sa.text("CREATE TABLE physical_groups (group_pk INTEGER PRIMARY KEY, label TEXT)"))
        connection.execute(sa.text("CREATE TABLE private_membership (user_fk INTEGER, group_fk INTEGER)"))
        connection.execute(sa.text("INSERT INTO physical_users (user_pk, label) VALUES (1, 'Ada'), (2, 'Bea')"))
        connection.execute(sa.text("INSERT INTO physical_groups (group_pk, label) VALUES (10, 'Core'), (11, 'Platform'), (12, 'Data')"))
        connection.execute(sa.text("INSERT INTO private_membership (user_fk, group_fk) VALUES (1, 10), (1, 11), (1, 12)"))
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {
            "Group": {
                "description": "A group.", "source": "physical_groups", "key": {"parts": ["id"]}, "title": "label",
                "properties": {"id": {"type": "int", "source": "group_pk", "visibility": "internal", "description": "Identity."}, "label": {"type": "string", "description": "Label."}},
            },
            "User": {
                "description": "A user.", "source": "physical_users", "key": {"parts": ["id"]}, "title": "label",
                "properties": {"id": {"type": "int", "source": "user_pk", "visibility": "internal", "description": "Identity."}, "label": {"type": "string", "description": "Label."}},
                "links": {"groups": {
                    "target": "Group", "description": "User groups.",
                    "multiplicity": {"targets_per_source": "zero_or_many", "sources_per_target": "zero_or_many"},
                    "inverse": {"name": "users", "description": "Group users."},
                    "binding": {"through": {"join_table": "private_membership", "source_columns": ["user_fk"], "target_columns": ["group_fk"]}},
                }},
            },
        },
    }), engine)

    stats = service.profile_property_stats("User", "groups.label")

    assert stats["rows"] == 2
    assert stats["non_null"] == 1
    assert stats["null_rate"] == 0.5
    assert stats["distinct"] == 3
    assert service.profile_property_values("User", "groups.label")["values"] == [
        {"value": "Platform", "count": 1},
        {"value": "Data", "count": 1},
        {"value": "Core", "count": 1},
        {"value": None, "count": 1},
    ]


def test_expand_exposes_tbox_links_without_modeled_sql_authoring_schema() -> None:
    """Expansion returns T-Box facts, never generated hidden-key SQL fragments."""
    engine = sa.create_engine("sqlite://")
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {
            "Group": {
                "description": "A group.", "source": "private_groups_732", "key": {"parts": ["id"]}, "title": "label",
                "properties": {
                    "id": {"type": "int", "source": "group_pk", "visibility": "internal", "description": "Identity."},
                    "label": {"type": "string", "source": "group_label", "description": "Label."},
                },
            },
            "User": {
                "description": "A user.", "source": "private_users_917", "key": {"parts": ["id"]}, "title": "label",
                "properties": {
                    "id": {"type": "int", "source": "user_pk", "visibility": "internal", "description": "Identity."},
                    "label": {"type": "string", "source": "user_label", "description": "Label."},
                },
                "links": {"groups": {
                    "target": "Group", "description": "User groups.",
                    "multiplicity": {"targets_per_source": "zero_or_many", "sources_per_target": "zero_or_many"},
                    "inverse": {"name": "users", "description": "Group users."},
                    "binding": {"through": {"join_table": "private_membership_440", "source_columns": ["member_user_fk"], "target_columns": ["member_group_fk"]}},
                }},
            },
        },
    }), engine)

    concept = service.expand("User")["concept"]
    serialized = json.dumps(concept, sort_keys=True)

    assert concept["links"]["groups"]["target"] == "Group"
    assert "modeled_sql" not in concept
    for physical_mapping in ("private_users_917", "private_groups_732", "private_membership_440", "member_user_fk", "member_group_fk"):
        assert physical_mapping not in serialized


def test_optional_direct_to_many_stats_use_root_grain_for_null_rate() -> None:
    """A fan-out must not let child values exceed the number of root Users."""
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, label TEXT)"))
        connection.execute(sa.text("CREATE TABLE groups (id INTEGER PRIMARY KEY, user_id INTEGER, label TEXT)"))
        connection.execute(sa.text("INSERT INTO users (id, label) VALUES (1, 'Ada'), (2, 'Bea')"))
        connection.execute(sa.text("INSERT INTO groups (id, user_id, label) VALUES (10, 1, 'Core'), (11, 1, 'Platform')"))
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {
            "Group": {
                "description": "A group.", "source": "groups", "key": {"parts": ["id"]}, "title": "label",
                "properties": {
                    "id": {"type": "int", "visibility": "internal", "description": "Identity."},
                    "user_id": {"type": "int", "visibility": "internal", "description": "User binding."},
                    "label": {"type": "string", "description": "Label."},
                },
            },
            "User": {
                "description": "A user.", "source": "users", "key": {"parts": ["id"]}, "title": "label",
                "properties": {
                    "id": {"type": "int", "visibility": "internal", "description": "Identity."},
                    "label": {"type": "string", "description": "Label."},
                },
                "links": {"groups": {
                    "target": "Group", "description": "User groups.",
                    "multiplicity": {"targets_per_source": "zero_or_many", "sources_per_target": "zero_or_one"},
                    "inverse": {"name": "user", "description": "Owning user."},
                    "binding": {"direct": {"pairs": [{"source_property": "id", "target_property": "user_id"}]}},
                }},
            },
        },
    }), engine)

    stats = service.profile_property_stats("User", "groups.label")

    assert stats["rows"] == 2
    assert stats["non_null"] == 1
    assert stats["null_rate"] == 0.5
    assert stats["distinct"] == 2


def test_stats_omit_unsupported_boolean_and_json_extrema() -> None:
    """PostgreSQL has no MIN/MAX aggregate for bool or json semantic values."""
    engine = sa.create_engine("sqlite://")
    service = OdaService(parse_tbox({
        "version": 4,
        "object_types": {"Flag": {
            "description": "A feature flag.", "source": "flags", "key": {"parts": ["id"]}, "title": "enabled",
            "properties": {
                "id": {"type": "int", "visibility": "internal", "description": "Identity."},
                "enabled": {"type": "boolean", "description": "Whether enabled."},
                "payload": {"type": "json", "description": "JSON payload."},
            },
        }},
    }), engine)
    generated_sql: list[str] = []

    def capture(sql: str, _parameters: dict[str, object]):
        generated_sql.append(sql)
        return "", "", ExecutedModeledQuery(
            items=[{"__rows": 2, "__nn_1": 2, "__di_1": 2, "__nn_2": 1}],
            truncated=False,
            truncation_reasons=(),
        )

    service._exploration._query_modeled_sql = capture

    stats = {column["property"]: column for column in service.profile_property_stats("Flag")["columns"]}

    assert "MIN(" not in generated_sql[0] and "MAX(" not in generated_sql[0]
    assert "min" not in stats["enabled"] and "max" not in stats["enabled"]
    assert "min" not in stats["payload"] and "max" not in stats["payload"]
    assert stats["payload"]["distinct"] is None
