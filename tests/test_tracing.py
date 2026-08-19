"""Tests for OpenTelemetry tracing (SPEC §13): spans around tool calls."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from ontoda.api.app import create_app
from ontoda.service import OntodaService
from ontoda.tenants import TenantRegistry
from ontoda.tbox.loader import load_tbox

API_KEY = "test-key"


@pytest.fixture(scope="module")
def spans(engine):
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)

    registry = TenantRegistry()
    registry.register_service(
        API_KEY, OntodaService(load_tbox("examples/chinook.yaml"), engine)
    )
    client = TestClient(create_app(registry))
    client.post(
        "/tools/recall_ontology",
        json={"query": "bill"},
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    client.post(
        "/tools/query_ontology",
        json={"query": {"select": "Nope"}},
        headers={"Authorization": f"Bearer {API_KEY}"},
    )
    exporter.force_flush()
    return exporter.get_finished_spans()


def _names(spans) -> list[str]:
    return [s.name for s in spans]


def test_tool_spans_recorded(spans) -> None:
    names = _names(spans)
    assert "tool:recall_ontology" in names
    assert "tool:query_ontology" in names


def test_tool_span_carries_outcome_attributes(spans) -> None:
    recall = next(s for s in spans if s.name == "tool:recall_ontology")
    assert recall.attributes.get("tool") == "recall_ontology"
    assert recall.attributes.get("ok") == "true"

    failed = next(s for s in spans if s.name == "tool:query_ontology")
    assert failed.attributes.get("ok") == "false"
    assert failed.attributes.get("code") == "unknown_concept"


def test_service_span_is_child_of_tool_span(spans) -> None:
    recall = next(s for s in spans if s.name == "tool:recall_ontology")
    service_spans = [
        s for s in spans if s.name == "service:recall" and s.parent is not None
    ]
    assert service_spans
    assert any(s.parent.span_id == recall.context.span_id for s in service_spans)


def test_http_request_span_recorded(spans) -> None:
    assert any(s.name == "http_request" and s.attributes.get("path") == "/tools/recall_ontology" for s in spans)
