"""Contract tests for Prometheus/Grafana assets and operator documentation."""

from __future__ import annotations

import json
from pathlib import Path

import yaml


def test_alert_rules_are_valid_yaml_with_the_expected_alerts() -> None:
    path = Path("deploy/prometheus/oda-alerts.yml")
    assert path.exists()

    rules = yaml.safe_load(path.read_text(encoding="utf-8"))
    alerts = {rule["alert"] for group in rules["groups"] for rule in group["rules"]}
    assert alerts == {
        "OdaReadinessFailed",
        "OdaToolServerErrorRateHigh",
        "OdaToolLatencyHigh",
        "OdaSchemaDriftDetected",
        "OdaAdmissionRejectionsHigh",
    }
    expressions = " ".join(rule["expr"] for group in rules["groups"] for rule in group["rules"])
    assert "oda_readiness_checks_total" in expressions
    assert "oda_errors_total" in expressions
    assert "oda_tool_latency_seconds_sum" in expressions
    assert "oda_rate_limited_total" in expressions


def test_dashboard_is_valid_json_with_expected_operational_panels() -> None:
    path = Path("deploy/grafana/oda-overview.json")
    assert path.exists()

    dashboard = json.loads(path.read_text(encoding="utf-8"))
    titles = {panel["title"] for panel in dashboard["panels"]}
    assert dashboard["title"] == "ODA Overview"
    assert {
        "Readiness",
        "Tool traffic and errors",
        "Mean tool latency",
        "Query protection",
        "Admission rejections",
    } <= titles


def test_operator_docs_describe_mvp_metrics_and_slo_exclusions() -> None:
    metrics_path = Path("docs/operations/metrics.md")
    slo_path = Path("docs/operations/slo.md")
    assert metrics_path.exists()
    assert slo_path.exists()

    metrics_doc = metrics_path.read_text(encoding="utf-8")
    slo_doc = slo_path.read_text(encoding="utf-8")
    for name in (
        "oda_http_requests_total",
        "oda_errors_total",
        "oda_readiness_checks_total",
        "oda_query_budget_rejections_total",
        "oda_query_truncations_total",
    ):
        assert name in metrics_doc
    assert "validation_error" in slo_doc
    assert "rate_limited" in slo_doc
    assert "99.9%" in slo_doc
