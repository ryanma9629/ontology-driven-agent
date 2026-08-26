"""Tests for snapshot lifecycle (SPEC §11, ADR-0005): index, list, GC."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from oda.context.recall import HashEmbedder, RecallIndex, tbox_hash
from oda.context.recall.snapshots import gc_snapshots, list_snapshots, register
from oda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def tbox():
    return load_tbox("examples/chinook/tbox.yaml")


def test_register_and_list(engine, tbox) -> None:
    h = tbox_hash(tbox)
    register(engine, h)
    hashes = [s["snapshot_hash"] for s in list_snapshots(engine)]
    assert h in hashes


def test_gc_removes_old_snapshots_and_index_rows(engine, tbox) -> None:
    h_new = tbox_hash(tbox)
    register(engine, h_new)
    RecallIndex(engine, HashEmbedder(dimension=128)).index_tbox(tbox, h_new)

    # fabricate an old snapshot with an index, bypassing the API
    import uuid

    h_old = f"old-{uuid.uuid4().hex}"
    vec128 = "[" + ",".join(["1.0"] * 128) + "]"
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO oda.snapshots (snapshot_hash, created_at, last_indexed_at) "
                "VALUES (:h, now() - interval '40 days', now() - interval '40 days')"
            ),
            {"h": h_old},
        )
        conn.execute(
            sa.text(
                "INSERT INTO oda.recall_index "
                "(snapshot_hash, kind, entry_id, domains, name, tokens, embedding) "
                "VALUES (:h, 'object_type', 'x', '{}', 'x', '{}', :v)"
            ),
            {"h": h_old, "v": vec128},
        )

    removed = gc_snapshots(engine, older_than_days=30)
    assert removed >= 1
    remaining = {s["snapshot_hash"] for s in list_snapshots(engine)}
    assert h_old not in remaining
    assert h_new in remaining  # recent snapshot survives
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text("SELECT count(*) FROM oda.recall_index WHERE snapshot_hash = :h"),
            {"h": h_old},
        ).scalar_one()
    assert rows == 0


def test_gc_keeps_recent(engine, tbox) -> None:
    h = tbox_hash(tbox)
    register(engine, h)
    removed = gc_snapshots(engine, older_than_days=30)
    hashes = {s["snapshot_hash"] for s in list_snapshots(engine)}
    assert h in hashes  # recent snapshot is never collected
