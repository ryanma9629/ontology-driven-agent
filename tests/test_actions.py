"""Tests for action audit, approval, and idempotency (SPEC §13, ADR-0006)."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ontoda.errors import OntodaError
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox


def _audit_rows(engine, concept, action) -> list[str]:
    with engine.connect() as conn:
        return (
            conn.execute(
                sa.text(
                    "SELECT result_status FROM ontoda.action_audit "
                    "WHERE concept = :c AND action = :a ORDER BY id"
                ),
                {"c": concept, "a": action},
            )
            .scalars()
            .all()
        )


def test_write_action_is_audited_and_executes(engine) -> None:
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine, allow_write_actions=True)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE track SET unit_price = 0.99 WHERE track_id = 1"))
    service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 1.29})
    assert _audit_rows(engine, "Track", "set_unit_price")[-1] == "ok"
    with engine.connect() as conn:
        price = conn.execute(sa.text("SELECT unit_price FROM track WHERE track_id = 1")).scalar_one()
    assert float(price) == 1.29
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE track SET unit_price = 0.99 WHERE track_id = 1"))


def test_read_action_is_audited(engine) -> None:
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine)
    service.invoke_action("Customer", "lookup_invoices", key=1)
    assert _audit_rows(engine, "Customer", "lookup_invoices")[-1] == "ok"


def test_failed_write_action_is_audited_as_error(tmp_path, engine) -> None:
    yaml_file = tmp_path / "bad_action.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  X:\n"
        "    description: x\n"
        "    source: track\n"
        "    key: track_id\n"
        "    actions:\n"
        "      boop:\n"
        "        description: d\n"
        "        effect: sql\n"
        "        sql:\n"
        "          write: true\n"
        "          statement: \"UPDATE no_such_table SET a = 1\"\n",
        encoding="utf-8",
    )
    service = OntodaService(load_tbox(str(yaml_file)), engine, allow_write_actions=True)
    with pytest.raises(Exception):
        service.invoke_action("X", "boop", key=1)
    assert _audit_rows(engine, "X", "boop")[-1] == "error"


def test_write_action_requests_approval_when_disabled(engine) -> None:
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine)  # writes off
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 3.5})
    assert exc.value.code == "action_needs_approval"
    approval_id = exc.value.details["approval_id"]
    assert any(a["id"] == approval_id for a in service.list_approvals(status="pending"))


def test_approve_then_execute(engine) -> None:
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine)  # writes off
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 2.5})
    approval_id = exc.value.details["approval_id"]
    service.approve_approval(approval_id)
    result = service.invoke_action(
        "Track", "set_unit_price", key=1, args={"unit_price": 2.5}, approval_id=approval_id
    )
    assert "rowcount" in result
    with engine.connect() as conn:
        price = conn.execute(sa.text("SELECT unit_price FROM track WHERE track_id = 1")).scalar_one()
    assert float(price) == 2.5
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE track SET unit_price = 0.99 WHERE track_id = 1"))


def test_denied_approval_does_not_execute(engine) -> None:
    service = OntodaService(load_tbox("examples/chinook.yaml"), engine)  # writes off
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 4.0})
    denied_id = exc.value.details["approval_id"]
    service.deny_approval(denied_id)
    with pytest.raises(OntodaError) as exc2:
        service.invoke_action(
            "Track", "set_unit_price", key=1, args={"unit_price": 4.0}, approval_id=denied_id
        )
    assert exc2.value.code == "action_needs_approval"


def test_non_idempotent_action_deduped_by_key(engine) -> None:
    import uuid

    service = OntodaService(load_tbox("examples/chinook.yaml"), engine, allow_write_actions=True)
    key = f"test-{uuid.uuid4()}"
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE track SET unit_price = 1.00 WHERE track_id = 2"))
    try:
        first = service.invoke_action(
            "Track", "bump_price", key=2, args={"delta": 0.25}, idempotency_key=key
        )
        second = service.invoke_action(
            "Track", "bump_price", key=2, args={"delta": 0.25}, idempotency_key=key
        )
        assert first == second  # replayed, not re-executed
        with engine.connect() as conn:
            price = conn.execute(
                sa.text("SELECT unit_price FROM track WHERE track_id = 2")
            ).scalar_one()
        assert float(price) == 1.25  # applied exactly once
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE track SET unit_price = 1.00 WHERE track_id = 2"))
            conn.execute(
                sa.text("DELETE FROM ontoda.action_idempotency WHERE idempotency_key = :k"),
                {"k": key},
            )
