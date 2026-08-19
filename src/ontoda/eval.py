"""Recall golden-set evaluation (SPEC §13): precision@k / recall@k.

A golden set is a list of ``{query, expected: [concept names]}`` items.
``evaluate`` runs each query through a recall callable and scores the
returned cards against the expected concepts. The CLI
(``ontoda eval-recall``) wires this to a live service and enforces
optional CI gates (``--min-precision`` / ``--min-recall``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

RecallFn = Callable[[str, int], Sequence[dict]]


@dataclass
class QueryEval:
    query: str
    expected: list[str]
    precision_at_k: float
    recall_at_k: float
    hits: list[str] = field(default_factory=list)


@dataclass
class EvalResult:
    """All per-query evaluations plus aggregate means."""

    queries: list[QueryEval]

    def aggregate(self) -> dict:
        return _aggregate(self.queries)


def _aggregate(queries: Sequence[QueryEval]) -> dict:
    if not queries:
        return {"mean_precision_at_k": 0.0, "mean_recall_at_k": 0.0}
    return {
        "mean_precision_at_k": sum(q.precision_at_k for q in queries) / len(queries),
        "mean_recall_at_k": sum(q.recall_at_k for q in queries) / len(queries),
    }


def evaluate(
    golden: Sequence[dict],
    recall_fn: RecallFn,
    k: int = 3,
) -> EvalResult:
    """Score each golden query against the recall callable.

    ``recall_fn(query, top_k)`` returns cards as dicts with a ``name`` key
    (the shape produced by ``OntodaService.recall``).
    """
    results: list[QueryEval] = []
    for item in golden:
        query = item["query"]
        expected = list(item.get("expected", []))
        cards = recall_fn(query, top_k=k)
        names = [card.get("name") for card in cards]
        hits = [name for name in names if name in expected]
        precision = len(hits) / k if names else 0.0
        recall = len(hits) / len(expected) if expected else 0.0
        results.append(
            QueryEval(
                query=query,
                expected=expected,
                precision_at_k=precision,
                recall_at_k=recall,
                hits=hits,
            )
        )
    return EvalResult(queries=results)
