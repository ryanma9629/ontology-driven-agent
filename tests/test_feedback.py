"""Tests for the recall feedback loop (SPEC §13): capture + alias suggestions."""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.transport.rest.app import create_app
from oda.application.feedback_store import ensure_table, report
from oda.application.service import OdaService
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox

API_KEY = "test-key"


@pytest.fixture(scope="module")
def service(engine):
    ensure_table(engine)
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, tenant="acme")


def test_record_and_report_suggests_aliases(service, engine) -> None:
    # isolate: the feedback table persists across runs
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM oda.recall_feedback WHERE tenant = 'acme'"))
    # a query that keeps getting thumbs-down for a concept suggests aliases
    for _ in range(3):
        service.recall_feedback("bill", "Invoice", liked=False)
    service.recall_feedback("bill", "Invoice", liked=True)  # one positive: excluded
    rows = report(service._engine, min_downvotes=2)
    assert any(
        r["concept"] == "Invoice" and "bill" in r["query"] and r["downvotes"] >= 3
        for r in rows
    )


def test_positive_feedback_only_produces_no_suggestions(service, engine) -> None:
    service.recall_feedback("song", "Track", liked=True)
    rows = report(service._engine, min_downvotes=1)
    assert all("song" not in r["query"] for r in rows)


def test_feedback_report_returns_query_words_as_candidate_aliases(service, engine) -> None:
    service.recall_feedback("receipt statement", "Invoice", liked=False)
    rows = report(service._engine, min_downvotes=1)
    suggestion = next(r for r in rows if r["concept"] == "Invoice" and "receipt statement" in r["query"])
    assert suggestion["suggested_aliases"]  # words from the failing query


def test_service_delegates_feedback_report_to_feedback_operations(service, monkeypatch) -> None:
    expected = {"suggestions": [{"concept": "Invoice"}]}

    class Feedback:
        def report(self, minimum=None):
            assert minimum == 3
            return expected

    monkeypatch.setattr(service, "_feedback", Feedback(), raising=False)
    assert service.feedback_report(3) == expected


def test_rest_feedback_endpoint(engine) -> None:
    registry = TenantRegistry()
    registry.register_service(
        API_KEY, OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, tenant="acme")
    )
    client = TestClient(create_app(registry))
    ok = client.post(
        "/feedback/recall",
        json={"query": "album record", "concept": "Album", "liked": False},
        headers={"Authorization": f"Bearer {API_KEY}"},
    ).json()
    assert ok["ok"] is True

    denied = client.post(
        "/feedback/recall",
        json={"query": "x", "concept": "Album", "liked": True},
    ).json()
    assert denied["ok"] is False
    assert denied["error"]["code"] == "permission_denied"


def test_record_question_and_report(service, engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM oda.question_feedback WHERE tenant = 'acme'"))
    attempts = [{"tool": "query_ontology", "arguments": {"select": "Invoice"}, "outcome": True}]
    service.record_question("top countries?", succeeded=False, attempts=attempts)
    service.record_question("top countries?", succeeded=False, attempts=attempts)
    service.record_question("top countries?", succeeded=True, attempts=[])
    service.record_question("simple question", succeeded=True, attempts=[])
    rows = service.question_feedback_report(min_failures=2)["failed_questions"]
    assert any(
        r["question"] == "top countries?" and r["failures"] == 2 and r["last_attempts"]
        for r in rows
    )
    assert all(r["question"] != "simple question" for r in rows)


def test_question_report_empty_without_failures(service, engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("DELETE FROM oda.question_feedback WHERE tenant = 'acme'"))
    service.record_question("fine question", succeeded=True, attempts=[])
    assert service.question_feedback_report(min_failures=1)["failed_questions"] == []


def test_error_report_aggregates_by_tool_and_code(service, engine) -> None:
    """Failed-question attempts aggregate by (tool, error_code)."""
    from oda.application.feedback_store import error_report, record_question

    with engine.begin() as conn:
        conn.execute(
            sa.text("DELETE FROM oda.question_feedback WHERE tenant = 'acme'")
        )
    record_question(
        engine, tenant="acme", snapshot_hash="h",
        question="q1", succeeded=False,
        attempts=[{"tool": "query_ontology", "ok": False, "error_code": "unknown_concept"}],
    )
    record_question(
        engine, tenant="acme", snapshot_hash="h",
        question="q1", succeeded=False,
        attempts=[{"tool": "query_ontology", "ok": False, "error_code": "unknown_concept"}],
    )
    record_question(
        engine, tenant="acme", snapshot_hash="h",
        question="q1", succeeded=False,
        attempts=[{"tool": "query_ontology", "ok": False, "error_code": "query_too_expensive"}],
    )
    rows = error_report(engine, min_failures=2, tenant="acme")
    by_code = {(r["tool"], r["error_code"]): r["failures"] for r in rows}
    assert by_code[("query_ontology", "unknown_concept")] == 2
    assert ("query_ontology", "query_too_expensive") not in by_code  # below threshold

    rows_any = error_report(engine, min_failures=1, tenant="acme")
    by_code_any = {(r["tool"], r["error_code"]): r["failures"] for r in rows_any}
    assert by_code_any[("query_ontology", "query_too_expensive")] == 1
