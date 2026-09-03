"""Tests for observability: per-tool metrics + structured request logs (SPEC §13)."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from oda.transport.rest.app import create_app
from oda.runtime.metrics import Metrics
from oda.application.service import OdaService
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox

API_KEY = "test-key"


@pytest.fixture
def client(engine):
    from oda.runtime.metrics import reset_metrics

    reset_metrics()  # isolate this module's metric assertions
    registry = TenantRegistry()
    registry.register_service(
        API_KEY, OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    )
    return TestClient(create_app(registry))


def _post(client, url, payload):
    return client.post(url, json=payload, headers={"Authorization": f"Bearer {API_KEY}"})


def test_metrics_registry_renders_prometheus_format() -> None:
    m = Metrics()
    m.inc("oda_tool_calls_total", tool="get_ontology_entity", ok="true")
    m.inc("oda_tool_calls_total", tool="get_ontology_entity", ok="true")
    m.observe("oda_tool_latency_seconds", 0.25, tool="get_ontology_entity")
    rendered = m.render()
    assert 'oda_tool_calls_total{ok="true",tool="get_ontology_entity"} 2' in rendered
    assert 'oda_tool_latency_seconds_sum{tool="get_ontology_entity"} 0.25' in rendered
    assert 'oda_tool_latency_seconds_count{tool="get_ontology_entity"} 1' in rendered


def test_tool_calls_and_errors_recorded(client) -> None:
    _post(client, "/tools/find_ontology_entities", {"query": "bill"})
    _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT nope.id AS id FROM Nope AS nope LIMIT 1", "parameters": {}},
    )
    rendered = client.get("/metrics").text
    assert 'oda_tool_calls_total{ok="true",tool="find_ontology_entities"} 1' in rendered
    assert 'oda_tool_calls_total{ok="false",tool="query_abox"} 1' in rendered
    assert 'oda_errors_total{code="validation_error",tool="query_abox"} 1' in rendered
    assert 'oda_recall_cards_total{tool="find_ontology_entities"} 1' in rendered
    assert 'oda_recall_exact_total{tool="find_ontology_entities"} 1' in rendered
    assert 'oda_tool_latency_seconds_count{tool="find_ontology_entities"} 1' in rendered


def test_query_rows_metric(client) -> None:
    _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT e.employee_id AS employee_id FROM Employee AS e LIMIT 100", "parameters": {}},
    )
    assert 'oda_query_rows_total{tool="query_abox"} 8' in client.get("/metrics").text


def test_ready_emits_one_metric_per_check(client) -> None:
    assert client.get("/ready").status_code == 200

    rendered = client.get("/metrics").text
    assert 'oda_readiness_checks_total{check="database",ok="true"} 1' in rendered
    assert 'oda_readiness_check_latency_seconds_count{check="pgvector"} 1' in rendered


def test_runtime_truncation_is_counted_by_reason(engine) -> None:
    from oda.runtime.config import OdaConfig
    from oda.runtime.metrics import reset_metrics

    reset_metrics()
    registry = TenantRegistry()
    registry.register_service(
        API_KEY,
        OdaService(
            load_tbox("examples/chinook/tbox.yaml"),
            engine,
            config=OdaConfig(query={"max_response_bytes": 150}),
        ),
    )
    client = TestClient(create_app(registry))

    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.billing_address AS billing_address FROM Invoice AS i LIMIT 5", "parameters": {}},
    ).json()

    # Runtime reasons are intentionally a bounded metrics-only dimension.  The
    # public Modeled SQL result contract exposes only the truncation fact.
    assert body["data"]["truncated"] is True
    assert 'oda_query_truncations_total{reason="response_bytes"} 1' in client.get("/metrics").text


def test_request_logging_is_structured_json(client, caplog) -> None:
    with caplog.at_level(logging.INFO, logger="oda.http"):
        response = _post(client, "/tools/get_ontology_entity", {"concept": "Track"})
    records = [r for r in caplog.records if r.name == "oda.http"]
    assert records
    import json

    payload = json.loads(records[-1].getMessage())
    assert payload["method"] == "POST"
    assert payload["path"] == "/tools/get_ontology_entity"
    assert payload["status"] == 200
    assert "latency_ms" in payload
    request_id = response.headers.get("X-Request-ID")
    assert request_id is not None
    assert payload["request_id"] == request_id


def test_http_metrics_use_normalized_route_and_no_request_id_label(client) -> None:
    response = _post(client, "/tools/get_ontology_entity", {"concept": "Track"})
    request_id = response.headers.get("X-Request-ID")
    assert request_id is not None

    rendered = client.get("/metrics").text
    assert 'oda_http_requests_total{method="POST",route="/tools/get_ontology_entity",status="200"} 1' in rendered
    assert 'oda_http_request_latency_seconds_count{method="POST",route="/tools/get_ontology_entity"} 1' in rendered
    assert "request_id" not in rendered
    assert request_id not in rendered


def test_metrics_inc_thread_safe() -> None:
    """Concurrent inc() calls must not lose counts (parallel tool calls)."""
    import threading

    from oda.runtime.metrics import Metrics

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


def test_metrics_reject_sensitive_label_names() -> None:
    metrics = Metrics()

    with pytest.raises(ValueError, match="tenant_id"):
        metrics.inc("oda_example_total", tenant_id="acme")

    with pytest.raises(ValueError, match="request_id"):
        metrics.observe("oda_example_seconds", 0.1, request_id="abc")


def test_query_budget_rejection_metric_has_only_budget_label(client) -> None:
    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1 OFFSET 10001", "parameters": {}},
    ).json()

    assert body["error"]["code"] == "query_too_expensive"
    assert body["error"]["details"] == {
        "budget": "max_offset", "failure_stage": "semantic_validation",
    }
    rendered = client.get("/metrics").text
    assert 'oda_query_budget_rejections_total{budget="max_offset"} 1' in rendered
    assert 'oda_errors_total{code="query_too_expensive",tool="query_abox"} 1' in rendered
