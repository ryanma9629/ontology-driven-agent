"""Durable Action invocation ledger tests using a disposable SQLite database."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import sqlalchemy as sa
import pytest

from oda.abox.actions.contracts import ActionActor, InvokeActionRequest
from oda.abox.actions.store import InvocationStore, migrate_action_metadata
from oda.abox.actions.validation import resolve_action, validate_intent
from oda.errors import OdaError
from oda.tbox.loader import parse_tbox


def _intent(key: str = "set-track-1-v1"):
    tbox = parse_tbox(
        {
            "version": 2,
            "object_types": {
                "Track": {
                    "description": "A sellable audio track.",
                    "source": "tracks",
                    "key": {"parts": ["track_id"]},
                    "title": "track_id",
                    "properties": {
                        "track_id": {"type": "int", "description": "Stable identity."}
                    },
                    "actions": {
                        "set_unit_price": {
                            "description": "Set a track price.",
                            "idempotent": True,
                            "inputs": {
                                "unit_price": {
                                    "type": "decimal",
                                    "required": True,
                                    "description": "The new price.",
                                }
                            },
                            "effect": "sql",
                            "sql": {
                                "write": True,
                                "statement": "UPDATE tracks SET unit_price = :unit_price WHERE track_id = :id",
                            },
                        }
                    },
                }
            },
        }
    )
    request = InvokeActionRequest.model_validate(
        {
            "mode": "execute",
            "concept": "Track",
            "action": "set_unit_price",
            "key": 1,
            "args": {"unit_price": "1.29"},
            "idempotency_key": key,
        }
    )
    return validate_intent(
        ActionActor("tenant-a", "service-agent"),
        request,
        resolve_action(tbox, "schema-v1", "Track", "set_unit_price"),
    )


@pytest.fixture()
def store():
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    migrate_action_metadata(engine)
    yield InvocationStore(engine)
    engine.dispose()


def test_reserve_replays_the_same_intent_under_one_principal_key(store) -> None:
    first = store.reserve(_intent())
    replay = store.reserve(_intent())

    assert replay.invocation_id == first.invocation_id
    assert replay.status == "prepared"
    assert store.event_count(first.invocation_id) == 1


def test_reserve_rejects_a_reused_key_for_different_intent(store) -> None:
    store.reserve(_intent("price-once"))

    with pytest.raises(OdaError, match="different Action intent"):
        store.reserve(_intent("price-once").__class__(
            **{**_intent("price-once").__dict__, "args": {"unit_price": "2.00"}}
        ))


def test_claim_transitions_a_ready_invocation_exactly_once(store) -> None:
    record = store.reserve(_intent())
    store.mark_ready(record.actor, record.invocation_id)

    first_claim = store.claim(record.actor, record.invocation_id)
    second_claim = store.claim(record.actor, record.invocation_id)
    assert first_claim is not None
    assert first_claim.status == "running"
    assert second_claim is None


def test_get_does_not_disclose_another_principals_invocation(store) -> None:
    record = store.reserve(_intent())

    with pytest.raises(OdaError, match="not found"):
        store.get(ActionActor("tenant-a", "another-principal"), record.invocation_id)


def test_concurrent_reservation_returns_one_invocation_for_one_owner_key(tmp_path) -> None:
    """The database uniqueness constraint, not process-local memory, deduplicates."""
    engine = sa.create_engine(
        f"sqlite+pysqlite:///{tmp_path / 'actions.sqlite'}",
        connect_args={"timeout": 5},
        poolclass=sa.pool.NullPool,
    )
    migrate_action_metadata(engine)
    barrier = Barrier(2)

    def reserve_once():
        barrier.wait()
        return InvocationStore(engine).reserve(_intent("concurrent-price-update"))

    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            records = list(workers.map(lambda _: reserve_once(), range(2)))
    finally:
        engine.dispose()

    assert records[0].invocation_id == records[1].invocation_id
