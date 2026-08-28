"""Tests for action audit, approval, and idempotency (SPEC §13, ADR-0006)."""

from __future__ import annotations

import httpx
import pytest
import sqlalchemy as sa

from oda.errors import OdaError
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox, parse_tbox


def test_service_delegates_invoke_action_to_action_operations(engine, monkeypatch) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    expected = {"rowcount": 1, "fixture": True}

    class Actions:
        def invoke(self, **kwargs):
            assert kwargs["concept"] == "Customer"
            assert kwargs["action_name"] == "lookup_invoices"
            assert kwargs["key"] == 1
            return expected

    monkeypatch.setattr(service, "_actions", Actions(), raising=False)
    assert service.invoke_action("Customer", "lookup_invoices", key=1) == expected


def _audit_rows(engine, concept, action) -> list[str]:
    with engine.connect() as conn:
        return (
            conn.execute(
                sa.text(
                    "SELECT result_status FROM oda.action_audit "
                    "WHERE concept = :c AND action = :a ORDER BY id"
                ),
                {"c": concept, "a": action},
            )
            .scalars()
            .all()
        )


def test_write_action_is_audited_and_executes(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, allow_write_actions=True)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE chinook.track SET unit_price = 0.99 WHERE track_id = 1"))
    service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 1.29})
    assert _audit_rows(engine, "Track", "set_unit_price")[-1] == "ok"
    with engine.connect() as conn:
        price = conn.execute(sa.text("SELECT unit_price FROM chinook.track WHERE track_id = 1")).scalar_one()
    assert float(price) == 1.29
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE chinook.track SET unit_price = 0.99 WHERE track_id = 1"))


def test_read_action_is_audited(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    service.invoke_action("Customer", "lookup_invoices", key=1)
    assert _audit_rows(engine, "Customer", "lookup_invoices")[-1] == "ok"


def test_failed_write_action_is_audited_as_error(tmp_path, engine) -> None:
    yaml_file = tmp_path / "bad_action.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  X:\n"
        "    description: x\n"
        "    source: chinook.track\n"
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
    service = OdaService(load_tbox(str(yaml_file)), engine, allow_write_actions=True)
    with pytest.raises(Exception):
        service.invoke_action("X", "boop", key=1)
    assert _audit_rows(engine, "X", "boop")[-1] == "error"


def test_write_action_requests_approval_when_disabled(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)  # writes off
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 3.5})
    assert exc.value.code == "action_needs_approval"
    approval_id = exc.value.details["approval_id"]
    assert any(a["id"] == approval_id for a in service.list_approvals(status="pending"))


def test_approve_then_execute(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)  # writes off
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 2.5})
    approval_id = exc.value.details["approval_id"]
    service.approve_approval(approval_id)
    result = service.invoke_action(
        "Track", "set_unit_price", key=1, args={"unit_price": 2.5}, approval_id=approval_id
    )
    assert "rowcount" in result
    with engine.connect() as conn:
        price = conn.execute(sa.text("SELECT unit_price FROM chinook.track WHERE track_id = 1")).scalar_one()
    assert float(price) == 2.5
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE chinook.track SET unit_price = 0.99 WHERE track_id = 1"))


def test_denied_approval_does_not_execute(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)  # writes off
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1, args={"unit_price": 4.0})
    denied_id = exc.value.details["approval_id"]
    service.deny_approval(denied_id)
    with pytest.raises(OdaError) as exc2:
        service.invoke_action(
            "Track", "set_unit_price", key=1, args={"unit_price": 4.0}, approval_id=denied_id
        )
    assert exc2.value.code == "action_needs_approval"


def test_non_idempotent_action_deduped_by_key(engine) -> None:
    import uuid

    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, allow_write_actions=True)
    key = f"test-{uuid.uuid4()}"
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE chinook.track SET unit_price = 1.00 WHERE track_id = 2"))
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
                sa.text("SELECT unit_price FROM chinook.track WHERE track_id = 2")
            ).scalar_one()
        assert float(price) == 1.25  # applied exactly once
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text("UPDATE chinook.track SET unit_price = 1.00 WHERE track_id = 2"))
            conn.execute(
                sa.text("DELETE FROM oda.action_idempotency WHERE idempotency_key = :k"),
                {"k": key},
            )


# -- dry-run preview -------------------------------------------------------


def test_sql_update_dry_run_does_not_change_data(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    with engine.connect() as conn:
        before = conn.execute(
            sa.text("SELECT unit_price FROM chinook.track WHERE track_id = 1")
        ).scalar_one()
    result = service.invoke_action(
        "Track", "set_unit_price", key=1, args={"unit_price": 1.29}, dry_run=True
    )
    assert result["dry_run"] is True
    assert result["rowcount"] == 1
    assert result["would_change"] is True
    with engine.connect() as conn:
        after = conn.execute(
            sa.text("SELECT unit_price FROM chinook.track WHERE track_id = 1")
        ).scalar_one()
    assert before == after  # rolled back


def test_sql_insert_dry_run_rolls_back(engine) -> None:
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    with engine.connect() as conn:
        track_id = conn.execute(
            sa.text(
                """
                SELECT t.track_id FROM chinook.track t
                WHERE NOT EXISTS (
                    SELECT 1 FROM chinook.playlist_track pt
                    WHERE pt.playlist_id = 1 AND pt.track_id = t.track_id
                )
                ORDER BY track_id
                LIMIT 1
                """
            )
        ).scalar_one()
        before = conn.execute(
            sa.text("SELECT count(*) FROM chinook.playlist_track WHERE playlist_id = 1")
        ).scalar_one()
    result = service.invoke_action(
        "Playlist", "add_track", key=1, args={"track_id": track_id}, dry_run=True
    )
    assert result["dry_run"] is True
    assert result["rowcount"] == 1
    with engine.connect() as conn:
        after = conn.execute(
            sa.text("SELECT count(*) FROM chinook.playlist_track WHERE playlist_id = 1")
        ).scalar_one()
    assert before == after


def test_http_dry_run_does_not_send_request(engine) -> None:
    service = OdaService(_http_tbox(), engine)
    result = service.invoke_action("Notification", "notify", key=1, dry_run=True)
    assert result["dry_run"] is True
    assert result["request"]["method"] == "POST"
    assert "example.com" in result["request"]["url"]


# -- http action execution -------------------------------------------------


def _http_tbox():
    return parse_tbox(
        {
            "object_types": {
                "Notification": {
                    "description": "A test-only external notification target.",
                    "source": "chinook.playlist",
                    "key": "playlist_id",
                    "actions": {
                        "notify": {
                            "description": "Send a test notification.",
                            "effect": "http",
                            "http": {"method": "POST", "url": "https://example.com/notify"},
                        }
                    },
                }
            }
        }
    )


def _http_service(engine, handler, allow_write_actions=True):
    import httpx

    service = OdaService(
        _http_tbox(),
        engine,
        allow_write_actions=allow_write_actions,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return service


def test_http_action_executes_with_mock_client(engine) -> None:
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"ok": True})

    service = _http_service(engine, handler)
    result = service.invoke_action("Notification", "notify", key=1)
    assert result["status"] == 200
    assert result["body"] == {"ok": True}
    assert calls[0].method == "POST"
    assert calls[0].url.host == "example.com"


def test_http_write_action_requests_approval(engine) -> None:
    service = _http_service(engine, lambda req: httpx.Response(200), allow_write_actions=False)
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Notification", "notify", key=1)
    assert exc.value.code == "action_needs_approval"


def test_http_action_error_on_non_2xx(engine) -> None:
    service = _http_service(engine, lambda req: httpx.Response(500, text="boom"))
    with pytest.raises(OdaError) as exc:
        service.invoke_action("Notification", "notify", key=1)
    assert exc.value.code == "http_error"
    assert "500" in exc.value.message
