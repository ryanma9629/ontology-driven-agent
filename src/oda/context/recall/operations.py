"""Snapshot-pinned T-Box Recall lifecycle."""

from __future__ import annotations

import math
import threading
from typing import Any, Callable, Sequence

from ...errors import OdaError
from ...tbox.model import TBox
from .eval import EvalResult, evaluate
from .index import RecallIndex


def _integer(value: Any, field: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise OdaError("validation_error", f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise OdaError("validation_error", f"{field} must be an integer") from exc
    raise OdaError("validation_error", f"{field} must be an integer")


def _number(value: Any, field: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise OdaError("validation_error", f"{field} must be a number")
    if isinstance(value, (int, float)):
        result = float(value)
    elif isinstance(value, str):
        try:
            result = float(value.strip())
        except ValueError as exc:
            raise OdaError("validation_error", f"{field} must be a number") from exc
    else:
        raise OdaError("validation_error", f"{field} must be a number")
    if not math.isfinite(result):
        raise OdaError("validation_error", f"{field} must be a finite number")
    return result


class RecallOperations:
    """Recall, index, and evaluate one immutable T-Box snapshot."""

    def __init__(
        self,
        *,
        tbox: TBox,
        snapshot_hash: str,
        index: RecallIndex,
        config: Any,
        emit: Callable[..., None],
    ) -> None:
        self._tbox, self._snapshot_hash, self._index = tbox, snapshot_hash, index
        self._config, self._emit = config, emit
        self._indexed = False
        self._lock = threading.Lock()

    def ensure_indexed(self) -> None:
        if not self._indexed:
            with self._lock:
                if not self._indexed:
                    self._index.index_tbox(self._tbox, self._snapshot_hash)
                    self._indexed = True

    def recall(
        self,
        query: str,
        top_k: Any = None,
        domain: Any = None,
        threshold: Any = None,
        token_budget: Any = None,
        kinds: Any = None,
    ) -> dict:
        if not isinstance(query, str):
            raise OdaError("validation_error", "query must be a string")
        if domain is not None and not isinstance(domain, str):
            raise OdaError("validation_error", "domain must be a string")
        if kinds is not None and (
            not isinstance(kinds, list)
            or any(not isinstance(kind, str) for kind in kinds)
        ):
            raise OdaError("validation_error", "kinds must be a list of strings")
        config = self._config
        top_k = _integer(top_k, "top_k")
        threshold = _number(threshold, "threshold")
        token_budget = _integer(token_budget, "token_budget")
        if top_k is None:
            top_k = config.top_k
        if threshold is None:
            threshold = config.threshold
        if token_budget is None:
            token_budget = config.token_budget
        self.ensure_indexed()
        result = self._index.recall(
            self._tbox,
            self._snapshot_hash,
            query,
            top_k=top_k,
            domain=domain,
            threshold=threshold,
            token_budget=token_budget,
            kinds=kinds,
        )
        from ...runtime.metrics import get_metrics
        from ...runtime.tracing import get_tracer
        cards = [
            {
                "kind": card.kind,
                "name": card.name,
                "domains": list(card.domains),
                "description": card.description,
                "payload": card.payload,
                "score": card.score,
            }
            for card in result.cards
        ]
        get_metrics().inc("oda_recall_cards_total", value=len(cards), tool="find_ontology_entities")
        get_metrics().inc("oda_recall_exact_total", value=result.exact_matches, tool="find_ontology_entities")
        with get_tracer().start_as_current_span("service:recall") as span:
            span.set_attribute("cards", len(cards))
            span.set_attribute("exact_matches", result.exact_matches)
            self._emit(
                "find_ontology_entities",
                query=query,
                cards=cards,
                exact=result.exact_matches,
            )
        return {
            "cards": cards,
            "exact_matches": result.exact_matches,
            "schema_ver": self._snapshot_hash,
        }

    def evaluate(
        self,
        golden: Sequence[dict],
        *,
        k: int = 3,
        threshold: Any = None,
    ) -> EvalResult:
        """Evaluate golden recall queries against this pinned snapshot."""
        self.ensure_indexed()

        def recall_fn(query: str, top_k: int) -> list[dict]:
            return self.recall(query, top_k=top_k, threshold=threshold)["cards"]

        return evaluate(golden, recall_fn, k=k)
