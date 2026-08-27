"""Regression tests for Rules as semantic T-Box definitions."""

from __future__ import annotations

from copy import deepcopy

import pytest

from oda.tbox.loader import TBoxError, parse_tbox


def _semantic_rule_tbox() -> dict:
    return {
        "version": 3,
        "domains": {"asset": "Customer asset analysis."},
        "object_types": {
            "Customer": {
                "description": "A bank customer.",
                "source": "customers",
                "key": {"parts": ["customer_id"]},
                "title": "customer_id",
                "properties": {
                    "customer_id": {"type": "string", "description": "Identity."}
                },
            }
        },
        "rules": {
            "customer_aum_significant_decline": {
                "code": "R001",
                "name": "Customer AUM significant decline",
                "purpose": "Identify customers with material asset decline.",
                "definition": "AUM decline is at least CNY 50,000 and 30%.",
                "aliases": ["AUM decline"],
                "domains": ["asset"],
            }
        },
    }


def test_v3_rule_accepts_a_minimal_business_definition() -> None:
    tbox = parse_tbox(_semantic_rule_tbox())

    rule = tbox.rules["customer_aum_significant_decline"]
    assert rule.name == "Customer AUM significant decline"
    assert rule.definition == "AUM decline is at least CNY 50,000 and 30%."
    assert rule.purpose == "Identify customers with material asset decline."


def test_v3_rule_rejects_the_removed_execution_schema() -> None:
    raw = deepcopy(_semantic_rule_tbox())
    raw["rules"]["customer_aum_significant_decline"]["implementation"] = {
        "query": {"select": "Customer"}
    }

    with pytest.raises(TBoxError, match="implementation"):
        parse_tbox(raw)


def test_v2_still_rejects_semantic_rules() -> None:
    raw = _semantic_rule_tbox()
    raw["version"] = 2

    with pytest.raises(TBoxError, match="version 3"):
        parse_tbox(raw)
