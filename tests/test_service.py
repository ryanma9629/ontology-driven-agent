"""Integration tests for the transport-agnostic OntodaService."""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from ontoda.errors import OntodaError
from ontoda.query.errors import QueryError
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox


@pytest.fixture(scope="module")
def service(engine):
    return OntodaService(load_tbox("examples/chinook.yaml"), engine)


def test_recall_lazy_indexes(service) -> None:
    result = service.recall("bill")
    assert result["cards"][0]["name"] == "Invoice"
    assert result["cards"][0]["score"] == 1.0


def test_expand_full_definition(service) -> None:
    definition = service.expand("Invoice")
    assert definition["concept"]["name"] == "Invoice"
    assert "customer" in definition["concept"]["links"]
    assert definition["concept"]["properties"]["total"]["type"] == "decimal"


def test_expand_unknown_concept(service) -> None:
    with pytest.raises(OntodaError) as exc:
        service.expand("Nope")
    assert exc.value.code == "unknown_concept"


def test_query_executes(service) -> None:
    result = service.query({"select": "Invoice", "limit": 3})
    assert len(result["items"]) == 3
    assert result["truncated"] is True
    assert result["next_cursor"] is not None


def test_query_unknown_select(service) -> None:
    with pytest.raises(QueryError) as exc:
        service.query({"select": "Nope"})
    assert exc.value.code == "unknown_concept"


def test_domains(service) -> None:
    result = service.domains()
    assert {d["name"] for d in result["domains"]} == {"catalog", "sales", "support"}


def test_invoke_read_action(service) -> None:
    result = service.invoke_action("Customer", "lookup_invoices", key=1)
    assert len(result["rows"]) > 0
    assert "invoice_id" in result["rows"][0]


def test_invoke_write_blocked_by_default(service) -> None:
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Playlist", "rename", key=1, args={"name": "x"})
    assert exc.value.code == "action_needs_approval"


def test_invoke_write_allowed_when_enabled(engine) -> None:
    service = OntodaService(
        load_tbox("examples/chinook.yaml"), engine, allow_write_actions=True
    )
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE playlist SET name = 'Music' WHERE playlist_id = 1"))
    result = service.invoke_action("Playlist", "rename", key=1, args={"name": "Chill"})
    assert result["rowcount"] == 1
    with engine.connect() as conn:
        name = conn.execute(sa.text("SELECT name FROM playlist WHERE playlist_id = 1")).scalar_one()
    assert name == "Chill"


def test_invoke_unknown_action(service) -> None:
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Playlist", "nope", key=1)
    assert exc.value.code == "unknown_concept"


def test_invoke_http_not_implemented(service) -> None:
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Playlist", "notify", key=1)
    assert exc.value.code == "validation_error"


def test_invoke_missing_required_input(service) -> None:
    with pytest.raises(OntodaError) as exc:
        service.invoke_action("Track", "set_unit_price", key=1)
    assert exc.value.code == "validation_error"


def test_service_query_emits_sql_and_rows(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.query({"select": "Invoice", "limit": 2})
    kinds = [k for k, _ in events]
    assert "query" in kinds
    event = dict(events)["query"]
    assert "SELECT" in event["sql"]
    assert event["rows"] == 2


def test_service_recall_emits_cards(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.recall("bill")
    event = dict(events)["recall"]
    assert event["cards"][0]["name"] == "Invoice"
    assert "score" in event["cards"][0]


def test_service_expand_and_action_emit(service) -> None:
    events: list[tuple[str, dict]] = []
    service.set_listener(lambda kind, payload: events.append((kind, payload)))
    service.expand("Invoice")
    service.invoke_action("Customer", "lookup_invoices", key=1)
    kinds = [k for k, _ in events]
    assert "expand" in kinds
    assert "action" in kinds
