"""Tests for OpenTelemetry tracing (SPEC §13): spans around tool calls."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from oda.transport.rest.app import create_app
from oda.application.service import OdaService
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox

API_KEY = "test-key"


@pytest.fixture(scope="module")
def spans(engine):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    registry = TenantRegistry()
    registry.register_service(
        API_KEY, OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    )
    client = TestClient(create_app(registry))
    recall_response = client.post(
        "/tools/find_ontology_entities",
        json={"query": "bill"},
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    query_response = client.post(
        "/tools/query_abox",
        json={"sql": "SELECT n.id AS id FROM Nope AS n LIMIT 1", "parameters": {}},
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    exporter.force_flush()
    return {
        "spans": exporter.get_finished_spans(),
        "request_ids": {
            "recall": recall_response.headers.get("X-Request-ID"),
            "query": query_response.headers.get("X-Request-ID"),
        },
    }


def _names(capture) -> list[str]:
    return [s.name for s in capture["spans"]]


def test_tool_spans_recorded(spans) -> None:
    names = _names(spans)
    assert "tool:find_ontology_entities" in names
    assert "tool:query_abox" in names


def test_tool_span_carries_outcome_attributes(spans) -> None:
    recall = next(s for s in spans["spans"] if s.name == "tool:find_ontology_entities")
    assert recall.attributes.get("tool") == "find_ontology_entities"
    assert recall.attributes.get("ok") == "true"

    failed = next(s for s in spans["spans"] if s.name == "tool:query_abox")
    assert failed.attributes.get("ok") == "false"
    assert failed.attributes.get("code") == "validation_error"


def test_service_span_is_child_of_tool_span(spans) -> None:
    recall = next(s for s in spans["spans"] if s.name == "tool:find_ontology_entities")
    service_spans = [
        s for s in spans["spans"] if s.name == "service:recall" and s.parent is not None
    ]
    assert service_spans
    assert any(s.parent.span_id == recall.context.span_id for s in service_spans)


def test_http_request_span_recorded(spans) -> None:
    http_span = next(
        s
        for s in spans["spans"]
        if s.name == "http_request" and s.attributes.get("path") == "/tools/find_ontology_entities"
    )
    tool_span = next(s for s in spans["spans"] if s.name == "tool:find_ontology_entities")
    assert spans["request_ids"]["recall"] is not None
    assert http_span.attributes.get("oda.request_id") == spans["request_ids"]["recall"]
    assert tool_span.attributes.get("oda.request_id") == spans["request_ids"]["recall"]
