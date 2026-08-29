"""Integration tests for the pgvector-backed T-Box recall index (SPEC §7/§11).

Requires the Chinook test database with the pgvector extension; skips when
either is unavailable.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from oda.context.recall import HashEmbedder, RecallError, RecallIndex, tbox_hash
from oda.tbox.loader import load_tbox, parse_tbox


@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook/tbox.yaml")


@pytest.fixture(scope="module")
def snapshot_hash(tbox):
    return tbox_hash(tbox)


@pytest.fixture(scope="module")
def index(vector_engine):
    return RecallIndex(vector_engine, HashEmbedder(dimension=128))


@pytest.fixture(scope="module")
def indexed(index, tbox, snapshot_hash):
    index.index_tbox(tbox, snapshot_hash)
    return index


@pytest.fixture(scope="module")
def rule_tbox():
    return parse_tbox(
        {
            "version": 3,
            "domains": {"sales": "Sales records.", "risk": "Risk controls."},
            "object_types": {
                "Customer": {
                    "description": "A customer account.", "domain": "sales", "source": "customers",
                    "key": {"parts": ["customer_id"]}, "title": "customer_id",
                    "properties": {"customer_id": {"type": "int", "description": "Identity."}},
                },
                "DormantCustomer": {
                    "description": "An imported dormant customer record.", "domain": "sales", "source": "dormant_customers",
                    "key": {"parts": ["customer_id"]}, "title": "customer_id",
                    "properties": {"customer_id": {"type": "int", "description": "Identity."}},
                },
            },
            "rules": {
                "dormant_customer_review": {
                    "code": "DORMANT-001", "name": "Dormant customer review",
                    "purpose": "Find customer accounts that may need attention.",
                    "definition": "A customer is dormant when they have not purchased recently.",
                    "aliases": ["inactive customer"], "domains": ["sales", "risk"],
                }
            },
        }
    )


@pytest.fixture(scope="module")
def rule_snapshot_hash(rule_tbox):
    return tbox_hash(rule_tbox)


@pytest.fixture(scope="module")
def rule_indexed(index, rule_tbox, rule_snapshot_hash):
    index.index_tbox(rule_tbox, rule_snapshot_hash)
    return index


def test_exact_name_match_ranks_first(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "Invoice")
    assert result.cards[0].name == "Invoice"
    assert result.cards[0].score == 1.0


def test_alias_exact_match(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "client")
    assert result.cards[0].name == "Customer"
    assert result.cards[0].score == 1.0


def test_property_name_is_semantic_not_exact(indexed, tbox, snapshot_hash) -> None:
    # SPEC §9: exact match covers name + aliases only; a property name must
    # surface semantically (score < 1.0), not hijack the top slot.
    # The hash embedder scores 'milliseconds' ~0.34, so drop the threshold.
    result = indexed.recall(tbox, snapshot_hash, "milliseconds", threshold=0.3)
    assert all(card.score < 1.0 for card in result.cards)  # no exact hijack
    assert "Track" in [card.name for card in result.cards]  # reachable semantically


def test_link_name_does_not_hijack_exact_match(indexed, tbox, snapshot_hash) -> None:
    # 'customers' is a link name on Employee but not a name/alias: it must
    # not produce a 1.0 exact hit for Employee
    result = indexed.recall(tbox, snapshot_hash, "customers")
    assert all(card.score < 1.0 for card in result.cards)


def test_semantic_recall_finds_track(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "piece of music", kinds=["object_type"])
    assert result.cards[0].name == "Track"


def test_exact_ranks_above_semantic(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "track")
    assert result.cards[0].score == 1.0


def test_domain_filter(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "invoice", domain="catalog")
    assert all(card.domains == ("catalog",) for card in result.cards)
    assert all(card.name != "Invoice" for card in result.cards)
    result = indexed.recall(tbox, snapshot_hash, "invoice", domain="sales")
    assert result.cards[0].name == "Invoice"


def test_threshold_excludes_semantic(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "music piece", threshold=0.99)
    assert all(card.score == 1.0 for card in result.cards)


def test_top_k_caps_results(indexed, tbox, snapshot_hash) -> None:
    result = indexed.recall(tbox, snapshot_hash, "music", top_k=2)
    assert len(result.cards) <= 2


def test_token_budget_limits_results(indexed, tbox, snapshot_hash) -> None:
    # threshold 0 keeps every non-negative match, so the budget actually cuts
    all_cards = indexed.recall(tbox, snapshot_hash, "music", threshold=0.0).cards
    assert len(all_cards) > 1
    tiny = indexed.recall(tbox, snapshot_hash, "music", threshold=0.0, token_budget=5).cards
    assert len(tiny) == 1


def test_card_contents(indexed, tbox, snapshot_hash) -> None:
    card = indexed.recall(tbox, snapshot_hash, "Invoice").cards[0]
    assert card.kind == "object_type"
    assert card.payload["properties"]["total"] == "decimal"
    assert card.payload["links"]["customer"] == {
        "target": "Customer",
        "multiplicity": {
            "targets_per_source": "exactly_one",
            "sources_per_target": "zero_or_many",
        },
    }
    assert card.description


def test_internal_properties_are_excluded_from_recall_text_and_cards() -> None:
    tbox = parse_tbox(
        {
            "version": 4,
            "object_types": {
                "Customer": {
                    "description": "A customer.", "source": "customer",
                    "key": {"parts": ["customer_id"]}, "title": "customer_id",
                    "properties": {"customer_id": {"type": "int", "description": "Identity."}},
                },
                "Invoice": {
                    "description": "An invoice.", "source": "invoice",
                    "key": {"parts": ["invoice_id"]}, "title": "invoice_id",
                    "properties": {
                        "invoice_id": {"type": "int", "description": "Identity."},
                        "customer_binding": {"type": "int", "visibility": "internal", "description": "Never recall this."},
                    },
                    "links": {
                        "customer": {
                            "target": "Customer", "description": "The customer.",
                            "multiplicity": {"targets_per_source": "zero_or_one", "sources_per_target": "zero_or_many"},
                            "inverse": {"name": "invoices", "description": "Customer invoices."},
                            "binding": {"direct": {"pairs": [{"source_property": "customer_binding", "target_property": "customer_id"}]}},
                        }
                    },
                },
            },
        }
    )
    recall = RecallIndex.__new__(RecallIndex)

    text = recall._blob("Invoice", tbox.object_types["Invoice"], "object_type")
    card = recall._card(tbox, "object_type", "Invoice", 1.0)

    assert "customer_binding" not in text
    assert "customer_binding" not in card.payload["properties"]


def test_unindexed_snapshot_raises_not_found(index, tbox) -> None:
    with pytest.raises(RecallError) as exc:
        index.recall(tbox, "deadbeef" * 8, "Invoice")
    assert exc.value.code == "not_found"


def test_invalid_arguments(indexed, tbox, snapshot_hash) -> None:
    with pytest.raises(RecallError):
        indexed.recall(tbox, snapshot_hash, "   ")
    with pytest.raises(RecallError):
        indexed.recall(tbox, snapshot_hash, "x", top_k=0)
    with pytest.raises(RecallError):
        indexed.recall(tbox, snapshot_hash, "x", threshold=1.5)
    with pytest.raises(RecallError):
        indexed.recall(tbox, snapshot_hash, "x", token_budget=0)


def test_index_is_idempotent(indexed, tbox, snapshot_hash) -> None:
    first = indexed.index_tbox(tbox, snapshot_hash)
    second = indexed.index_tbox(tbox, snapshot_hash)
    assert first == second == len(tbox.object_types) + len(tbox.rules)


def test_dimension_change_recreates_table(vector_engine, tbox, snapshot_hash) -> None:
    # Switching embedders (different dimension) must drop and recreate the
    # index table instead of failing on a vector(128) vs vector(8) mismatch.
    idx_a = RecallIndex(vector_engine, HashEmbedder(dimension=128), table="recall_index_dim")
    idx_a.index_tbox(tbox, snapshot_hash)
    idx_b = RecallIndex(vector_engine, HashEmbedder(dimension=8), table="recall_index_dim")
    idx_b.index_tbox(tbox, snapshot_hash)
    result = idx_b.recall(tbox, snapshot_hash, "Invoice")
    assert result.cards[0].name == "Invoice"
    with vector_engine.connect() as conn:
        dim = conn.execute(
            sa.text(
                "SELECT pg_catalog.format_type(a.atttypid, a.atttypmod) "
                "FROM pg_attribute a JOIN pg_class c ON c.oid = a.attrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'oda' AND c.relname = 'recall_index_dim' "
                "AND a.attname = 'embedding'"
            )
        ).scalar_one()
    assert dim == "vector(8)"


def test_rule_canonical_name_is_an_exact_match(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    card = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "dormant_customer_review", kinds=["rule"]).cards[0]
    assert card.kind == "rule" and card.name == "dormant_customer_review" and card.score == 1.0


@pytest.mark.parametrize("query", ["DORMANT-001", "Dormant customer review", "inactive customer"])
def test_rule_code_display_name_and_alias_are_exact_matches(rule_indexed, rule_tbox, rule_snapshot_hash, query) -> None:
    card = rule_indexed.recall(rule_tbox, rule_snapshot_hash, query, kinds=["rule"]).cards[0]
    assert card.kind == "rule" and card.name == "dormant_customer_review" and card.score == 1.0


def test_semantic_recall_finds_rule(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    cards = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "accounts with no recent purchases", threshold=0.0).cards
    assert any(card.kind == "rule" and card.name == "dormant_customer_review" for card in cards)


def test_kind_filter_returns_only_rules(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    cards = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "customer", threshold=0.0, kinds=["rule"]).cards
    assert cards and {card.kind for card in cards} == {"rule"}


def test_multi_domain_rule_filtering(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    cards = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "inactive customer", domain="risk").cards
    assert cards[0].kind == "rule" and cards[0].domains == ("sales", "risk")


def test_mixed_token_budget_counts_object_types_and_rules(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    cards = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "customer", threshold=0.0, token_budget=5).cards
    assert len(cards) == 1


def test_name_collision_returns_distinct_typed_cards(rule_indexed, rule_tbox, rule_snapshot_hash) -> None:
    cards = rule_indexed.recall(rule_tbox, rule_snapshot_hash, "DormantCustomer", threshold=0.0).cards
    assert {(card.kind, card.name) for card in cards} >= {("object_type", "DormantCustomer"), ("rule", "dormant_customer_review")}
