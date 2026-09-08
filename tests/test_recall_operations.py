from types import SimpleNamespace

from oda.context.recall.index import ConceptCard, RecallResult
from oda.context.recall.operations import RecallOperations
from oda.tbox.loader import parse_tbox


class RecallIndexStub:
    def __init__(self) -> None:
        self.indexed_snapshots: list[str] = []
        self.calls: list[dict] = []

    def index_tbox(self, _tbox, snapshot_hash: str) -> None:
        self.indexed_snapshots.append(snapshot_hash)

    def recall(self, _tbox, snapshot_hash: str, query: str, **options) -> RecallResult:
        self.calls.append({"snapshot_hash": snapshot_hash, "query": query, **options})
        return RecallResult(
            cards=[
                ConceptCard(
                    kind="object_type",
                    name="Invoice",
                    domains=("billing",),
                    description="An invoice.",
                    payload={"source": "invoices"},
                    score=1.0,
                )
            ],
            exact_matches=1,
        )


def _tbox():
    return parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Invoice": {
                    "description": "An invoice.",
                    "source": "invoices",
                    "key": {"parts": ["id"]},
                    "title": "id",
                    "properties": {"id": {"type": "int", "description": "Identity."}},
                }
            },
        }
    )


def test_recall_operations_own_pinned_index_recall_and_evaluation() -> None:
    index = RecallIndexStub()
    operations = RecallOperations(
        tbox=_tbox(),
        snapshot_hash="pinned-snapshot",
        index=index,  # type: ignore[arg-type]
        config=SimpleNamespace(top_k=8, threshold=0.4, token_budget=2_000),
        emit=lambda *_args, **_kwargs: None,
    )

    result = operations.recall("bill", top_k="2", threshold="0.0", token_budget="200")
    evaluation = operations.evaluate([{"query": "invoice", "expected": ["Invoice"]}], k=1)

    assert index.indexed_snapshots == ["pinned-snapshot"]
    assert index.calls[0] == {
        "snapshot_hash": "pinned-snapshot",
        "query": "bill",
        "top_k": 2,
        "domain": None,
        "threshold": 0.0,
        "token_budget": 200,
        "kinds": None,
    }
    assert result == {
        "cards": [
            {
                "kind": "object_type",
                "name": "Invoice",
                "domains": ["billing"],
                "description": "An invoice.",
                "payload": {"source": "invoices"},
                "score": 1.0,
            }
        ],
        "exact_matches": 1,
        "schema_ver": "pinned-snapshot",
    }
    assert evaluation.aggregate() == {"mean_precision_at_k": 1.0, "mean_recall_at_k": 1.0}


def test_recall_operations_indexes_empty_evaluation() -> None:
    index = RecallIndexStub()
    operations = RecallOperations(
        tbox=_tbox(),
        snapshot_hash="pinned-snapshot",
        index=index,  # type: ignore[arg-type]
        config=SimpleNamespace(top_k=8, threshold=0.4, token_budget=2_000),
        emit=lambda *_args, **_kwargs: None,
    )

    evaluation = operations.evaluate([], k=1)

    assert evaluation.queries == []
    assert index.indexed_snapshots == ["pinned-snapshot"]
    assert index.calls == []
