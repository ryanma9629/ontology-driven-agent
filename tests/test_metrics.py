"""Tests for observability: per-tool metrics + structured request logs (SPEC §13)."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient

from oda.transport.rest.app import create_app
from oda.runtime.metrics import Metrics
from oda.application.service import OdaService
from oda.context.recall import tbox_hash
from oda.rules.evaluator import RuleEvaluator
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
    _post(client, "/tools/query_abox", {"query": {"select": "Nope"}})
    rendered = client.get("/metrics").text
    assert 'oda_tool_calls_total{ok="true",tool="find_ontology_entities"} 1' in rendered
    assert 'oda_tool_calls_total{ok="false",tool="query_abox"} 1' in rendered
    assert 'oda_errors_total{code="unknown_concept",tool="query_abox"} 1' in rendered
    assert 'oda_recall_cards_total{tool="find_ontology_entities"} 1' in rendered
    assert 'oda_recall_exact_total{tool="find_ontology_entities"} 1' in rendered
    assert 'oda_tool_latency_seconds_count{tool="find_ontology_entities"} 1' in rendered


def test_query_rows_metric(client) -> None:
    _post(client, "/tools/query_abox", {"query": {"select": "Employee"}})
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
        {"query": {"select": "Invoice", "project": ["billing_address"], "limit": 5}},
    ).json()

    assert "response_bytes" in body["data"]["truncation_reasons"]
    assert 'oda_query_truncations_total{reason="response_bytes"} 1' in client.get("/metrics").text


def test_deferred_traverse_metric_does_not_export_a_tbox_link_name(engine) -> None:
    from oda.runtime.config import OdaConfig
    from oda.runtime.metrics import reset_metrics

    reset_metrics()
    registry = TenantRegistry()
    registry.register_service(
        API_KEY,
        OdaService(
            load_tbox("examples/chinook/tbox.yaml"),
            engine,
            config=OdaConfig(query={"max_deferred_traverse_rows": 1}),
        ),
    )
    client = TestClient(create_app(registry))

    _post(
        client,
        "/tools/query_abox",
        {
            "query": {
                "select": "Invoice",
                "where": {"invoice_id": 1},
                "traverse": [{"link": "lines", "project": ["quantity"]}],
            }
        },
    )

    rendered = client.get("/metrics").text
    assert 'oda_query_truncations_total{reason="deferred_traverse_rows"} 1' in rendered
    assert "deferred_traverse_rows:lines" not in rendered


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
        {"query": {"select": "Invoice", "offset": 10001}},
    ).json()

    assert body["error"]["code"] == "query_too_expensive"
    assert body["error"]["details"] == {"budget": "max_offset"}
    rendered = client.get("/metrics").text
    assert 'oda_query_budget_rejections_total{budget="max_offset"} 1' in rendered
    assert 'oda_errors_total{code="query_too_expensive",tool="query_abox"} 1' in rendered


def test_rule_evaluation_metrics_use_only_low_cardinality_labels() -> None:
    from oda.runtime.metrics import get_metrics, reset_metrics

    reset_metrics()
    tbox = load_tbox("tests/fixtures/tbox_rules.yaml")

    def runner(query, cursor=None, *, include_refs):
        return {
            "items": [{"customer_id": "c-1", "balance_delta": "-1"}],
            "truncated": False,
            "next_cursor": None,
        }

    RuleEvaluator(tbox, tbox_hash(tbox), runner).evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}
    )

    rendered = get_metrics().render()
    assert 'oda_rule_evaluations_total{status="success"} 1' in rendered
    assert 'oda_rule_evaluation_duration_seconds_count{status="success"} 1' in rendered
    assert "oda_rule_matches_total 1" in rendered
    assert 'oda_rule_evaluation_steps_total{step_type="query"} 1' in rendered
    assert "CustomerBalanceDecline" not in rendered
