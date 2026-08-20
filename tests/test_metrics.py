"""Tests for observability: per-tool metrics + structured request logs (SPEC §13)."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from ontoda.api.app import create_app
from ontoda.metrics import Metrics
from ontoda.service import OntodaService
from ontoda.tenants import TenantRegistry
from ontoda.tbox.loader import load_tbox

API_KEY = "test-key"


@pytest.fixture(scope="module")
def client(engine):
    from ontoda.metrics import reset_metrics

    reset_metrics()  # isolate this module's metric assertions
    registry = TenantRegistry()
    registry.register_service(
        API_KEY, OntodaService(load_tbox("examples/chinook.yaml"), engine)
    )
    return TestClient(create_app(registry))


def _post(client, url, payload):
    return client.post(url, json=payload, headers={"Authorization": f"Bearer {API_KEY}"})


def test_metrics_registry_renders_prometheus_format() -> None:
    m = Metrics()
    m.inc("ontoda_tool_calls_total", tool="expand", ok="true")
    m.inc("ontoda_tool_calls_total", tool="expand", ok="true")
    m.observe("ontoda_tool_latency_seconds", 0.25, tool="expand")
    rendered = m.render()
    assert 'ontoda_tool_calls_total{ok="true",tool="expand"} 2' in rendered
    assert 'ontoda_tool_latency_seconds_sum{tool="expand"} 0.25' in rendered
    assert 'ontoda_tool_latency_seconds_count{tool="expand"} 1' in rendered


def test_tool_calls_and_errors_recorded(client) -> None:
    _post(client, "/tools/recall_ontology", {"query": "bill"})
    _post(client, "/tools/query_ontology", {"query": {"select": "Nope"}})
    rendered = client.get("/metrics").text
    assert 'ontoda_tool_calls_total{ok="true",tool="recall_ontology"} 1' in rendered
    assert 'ontoda_tool_calls_total{ok="false",tool="query_ontology"} 1' in rendered
    assert 'ontoda_errors_total{code="unknown_concept"} 1' in rendered
    assert 'ontoda_recall_cards_total{tool="recall_ontology"} 1' in rendered
    assert 'ontoda_recall_exact_total{tool="recall_ontology"} 1' in rendered
    assert 'ontoda_tool_latency_seconds_count{tool="recall_ontology"} 1' in rendered


def test_query_rows_metric(client) -> None:
    _post(client, "/tools/query_ontology", {"query": {"select": "Employee"}})
    assert 'ontoda_query_rows_total{tool="query_ontology"} 8' in client.get("/metrics").text


def test_request_logging_is_structured_json(client, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="ontoda.http"):
        _post(client, "/tools/expand", {"concept": "Track"})
    records = [r for r in caplog.records if r.name == "ontoda.http"]
    assert records
    import json

    payload = json.loads(records[-1].getMessage())
    assert payload["method"] == "POST"
    assert payload["path"] == "/tools/expand"
    assert payload["status"] == 200
    assert "latency_ms" in payload


def test_metrics_inc_thread_safe() -> None:
    """Concurrent inc() calls must not lose counts (parallel tool calls)."""
    import threading

    from ontoda.metrics import Metrics

    metrics = Metrics()
    threads = [
        threading.Thread(
            target=lambda: [metrics.inc("x", 1.0, tool="t") for _ in range(100)]
        )
        for _ in range(10)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert 'x{tool="t"} 1000' in metrics.render()
