"""Observable recovery rules for analytical Reference Agent runs."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _eval_helper():
    source = Path(__file__).resolve().parents[1] / "examples" / "chinook" / "eval_demo.py"
    spec = importlib.util.spec_from_file_location("analytical_recovery_eval", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _events(
    *calls: tuple[str, dict, bool],
    repair_class: str = "fanout_aggregate_requires_preaggregation",
):
    events = []
    for index, (name, arguments, ok) in enumerate(calls, 1):
        call_id = f"call-{index}"
        events.append(("tool_started", {"call_id": call_id, "name": name, "arguments": arguments}))
        result = {"ok": ok, "data": {}} if ok else {
            "ok": False,
            "error": {
                "code": "validation_error",
                "details": {"repair_class": repair_class},
            },
        }
        events.append(("tool_finished", {"call_id": call_id, "name": name, "result": result}))
    return events


def test_changed_execute_after_grounding_counts_as_analytical_recovery():
    helper = _eval_helper()
    failed_sql = "SELECT customer.country AS country, SUM(customer.total) AS sales FROM Customer AS customer JOIN Invoice AS invoice ON customer.invoices = invoice GROUP BY customer.country LIMIT 10"
    recovered_sql = "WITH per_invoice AS (SELECT invoice.invoice_id AS invoice_id, customer.country AS country, MAX(invoice.total) AS invoice_total FROM Customer AS customer JOIN Invoice AS invoice ON customer.invoices = invoice GROUP BY invoice.invoice_id, customer.country) SELECT per_invoice.country AS country, SUM(per_invoice.invoice_total) AS sales FROM per_invoice AS per_invoice GROUP BY per_invoice.country LIMIT 10"

    failures = helper._failure_records(_events(
        ("query_abox", {"sql": failed_sql, "parameters": {}, "mode": "execute"}, False),
        ("find_entity_paths", {"concept_a": "Customer", "concept_b": "Invoice"}, True),
        ("get_modeled_sql_recipe", {"recipe": "multi_model_aggregate", "root_model": "Customer", "link_path": ["invoices"]}, True),
        ("query_abox", {"sql": recovered_sql, "parameters": {}, "mode": "execute"}, True),
    ))

    assert failures[0]["repaired"] is True


def test_unrelated_tool_success_does_not_count_as_analytical_recovery():
    helper = _eval_helper()
    failures = helper._failure_records(_events(
        ("query_abox", {"sql": "SELECT nope.value AS value FROM Nope AS nope LIMIT 1", "parameters": {}}, False),
        ("get_ontology_entity", {"concept": "Invoice"}, True),
    ))

    assert failures[0]["repaired"] is False


def test_expression_property_values_recovery_counts_stats_or_sample():
    helper = _eval_helper()
    events = [
        (
            "tool_started",
            {
                "call_id": "values",
                "name": "inspect_abox",
                "arguments": {"mode": "values", "concept": "Invoice", "property": "total"},
            },
        ),
        (
            "tool_finished",
            {
                "call_id": "values",
                "name": "inspect_abox",
                "result": {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "details": {"repair_class": "expression_property_values_unsupported"},
                    },
                },
            },
        ),
        (
            "tool_started",
            {
                "call_id": "stats",
                "name": "inspect_abox",
                "arguments": {"mode": "stats", "concept": "Invoice", "property": "total"},
            },
        ),
        (
            "tool_finished",
            {"call_id": "stats", "name": "inspect_abox", "result": {"ok": True, "data": {}}},
        ),
    ]

    failures = helper._failure_records(events)

    assert failures[0]["repaired"] is True


def test_simple_property_correction_counts_as_a_non_analytical_recovery():
    helper = _eval_helper()
    failed_sql = "SELECT invoice.nope AS nope FROM Invoice AS invoice LIMIT 1"
    corrected_sql = "SELECT invoice.invoice_id AS invoice_id FROM Invoice AS invoice LIMIT 1"

    failures = helper._failure_records(_events(
        ("query_abox", {"sql": failed_sql, "parameters": {}, "mode": "execute"}, False),
        ("query_abox", {"sql": corrected_sql, "parameters": {}, "mode": "execute"}, True),
        repair_class="public_property_required",
    ))

    assert failures[0]["repaired"] is True
