"""Read-only SQL inspection tests for Action previews."""

from __future__ import annotations

import sqlalchemy as sa
import pytest


def test_preview_rejects_private_extra_fields():
    from oda.abox.actions.inspection import _inspection_from_row
    resolved = _resolved_action(inspection_statement="SELECT TRUE AS allowed")
    with pytest.raises(OdaError, match="undeclared"):
        _inspection_from_row({"allowed": True, "state": {}, "preview": [
            {"property": "unit_price", "before": "0.99", "after": "1.29", "sql": "private binding"}
        ]}, resolved)

from oda.abox.actions.contracts import ActionActor, InvokeActionRequest
from oda.abox.actions.inspection import inspect_sql
from oda.abox.actions.validation import resolve_action, validate_intent
from oda.errors import OdaError
from oda.tbox.loader import parse_tbox


def _resolved_action(*, inspection_statement: str | None):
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
                        "track_id": {"type": "int", "description": "Stable identity."},
                        "unit_price": {"type": "decimal", "description": "Current price."},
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
                                **({"inspection_statement": inspection_statement} if inspection_statement else {}),
                            },
                        }
                    },
                }
            },
        }
    )
    return resolve_action(tbox, "schema-v1", "Track", "set_unit_price")


def _intent(resolved):
    return validate_intent(
        ActionActor("tenant-a", "service-agent"),
        InvokeActionRequest.model_validate(
            {
                "mode": "preview",
                "concept": "Track",
                "action": "set_unit_price",
                "key": 1,
                "args": {"unit_price": "1.29"},
                "idempotency_key": "preview-track-1-price",
            }
        ),
        resolved,
    )


def test_price_inspection_does_not_apply_the_write() -> None:
    engine = sa.create_engine("sqlite+pysqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE tracks (track_id INTEGER PRIMARY KEY, unit_price TEXT NOT NULL)"))
        conn.execute(sa.text("INSERT INTO tracks (track_id, unit_price) VALUES (1, '0.99')"))
    resolved = _resolved_action(
        inspection_statement=(
            "SELECT 1 AS allowed, json_object('unit_price', unit_price) AS state, "
            "json_array(json_object('property', 'unit_price', 'before', unit_price, "
            "'after', :unit_price)) AS preview FROM tracks WHERE track_id = :id"
        )
    )
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda conn, cursor, statement, params, context, many: statements.append(statement))

    observed = inspect_sql(engine, resolved, _intent(resolved))
    with engine.connect() as conn:
        price = conn.execute(sa.text("SELECT unit_price FROM tracks WHERE track_id = 1")).scalar_one()

    assert observed.allowed is True
    assert observed.preview.available is True
    assert observed.preview.changes[0]["property"] == "unit_price"
    assert price == "0.99"
    assert not any(statement.lstrip().upper().startswith("UPDATE") for statement in statements)


def test_mutating_action_without_inspection_is_not_previewable() -> None:
    resolved = _resolved_action(inspection_statement=None)

    with pytest.raises(OdaError, match="inspection_statement"):
        inspect_sql(sa.create_engine("sqlite+pysqlite:///:memory:"), resolved, _intent(resolved))
