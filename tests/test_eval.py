"""Tests for recall golden-set evaluation (SPEC §13): precision@k / recall@k.

Definitions: precision@k = relevant hits in the top-k / k; recall@k =
relevant hits in the top-k / number of expected concepts.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from oda.context.recall.eval import evaluate

GOLDEN = [
    {"query": "bill", "expected": ["Invoice"]},
    {"query": "piece of music", "expected": ["Track"]},
    {"query": "customer support", "expected": ["Customer", "Employee"]},
]


def _recall_fn(ranking: dict[str, list[str]]):
    def recall(query: str, top_k: int = 3) -> list[dict]:
        names = ranking.get(query, [])[:top_k]
        return [{"name": n} for n in names]

    return recall


def test_top_card_always_relevant_at_k1() -> None:
    ranking = {
        "bill": ["Invoice"],
        "piece of music": ["Track"],
        "customer support": ["Customer"],
    }
    results = {r.query: r for r in evaluate(GOLDEN, _recall_fn(ranking), k=1).queries}
    assert all(r.precision_at_k == 1.0 for r in results.values())
    assert results["bill"].recall_at_k == 1.0
    assert results["piece of music"].recall_at_k == 1.0
    assert results["customer support"].recall_at_k == 0.5  # 1 of 2 expected found


def test_partial_hits() -> None:
    ranking = {
        "bill": ["Invoice"],
        "piece of music": ["Genre", "Track", "Artist"],  # Track at rank 2
        "customer support": ["Employee"],  # one of two expected
    }
    results = {r.query: r for r in evaluate(GOLDEN, _recall_fn(ranking), k=3).queries}
    assert results["bill"].precision_at_k == pytest.approx(1 / 3)
    assert results["piece of music"].precision_at_k == pytest.approx(1 / 3)
    assert results["piece of music"].recall_at_k == 1.0  # Track found in top-3
    assert results["customer support"].precision_at_k == pytest.approx(1 / 3)
    assert results["customer support"].recall_at_k == 0.5


def test_empty_result_scores_zero() -> None:
    results = evaluate(GOLDEN, _recall_fn({}), k=3).queries
    assert all(r.precision_at_k == 0.0 for r in results)
    assert all(r.recall_at_k == 0.0 for r in results)


def test_hits_expose_matched_expected_names() -> None:
    results = evaluate(GOLDEN, _recall_fn({"bill": ["Customer", "Invoice"]}), k=3)
    assert results.queries[0].hits == ["Invoice"]


def test_aggregate_means() -> None:
    ranking = {
        "bill": ["Invoice"],
        "piece of music": ["Genre", "Track"],
        "customer support": ["Employee"],
    }
    results = evaluate(GOLDEN, _recall_fn(ranking), k=3)
    agg = results.aggregate()
    # precisions: 1/3, 1/3, 1/3 ; recalls: 1.0, 1.0, 0.5
    assert agg["mean_precision_at_k"] == pytest.approx(1 / 3)
    assert agg["mean_recall_at_k"] == pytest.approx((1.0 + 1.0 + 0.5) / 3)


def test_chinook_recall_golden_file_is_valid() -> None:
    path = Path("examples/chinook/recall_golden.yaml")
    golden = yaml.safe_load(path.read_text(encoding="utf-8"))

    assert isinstance(golden, list)
    assert len(golden) >= 8
    for item in golden:
        assert isinstance(item["query"], str)
        assert item["query"].strip()
        assert isinstance(item["expected"], list)
        assert item["expected"]
        assert all(isinstance(name, str) and name for name in item["expected"])
