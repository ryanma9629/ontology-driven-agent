"""Objective-suite metadata and terminal-quality report regressions."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _eval_helper():
    path = Path("examples/chinook/eval_demo.py")
    spec = importlib.util.spec_from_file_location("chinook_eval_objective_questions", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_annual_sales_objective_uses_the_loaded_chinook_fixture_window() -> None:
    helper = _eval_helper()

    questions = helper.load_trace_questions("examples/chinook/demo_questions.yaml", region="objective")
    annual = next(item for item in questions if item.id == "annual_sales_2021_2025")

    assert "2021" in annual.question
    assert "2025" in annual.question


def test_summary_reports_unrepaired_wound_down_and_terminal_quality_risks() -> None:
    helper = _eval_helper()
    records = [
        {
            "id": "highest_sales_month",
            "outcome": "wound_down",
            "attempts": [{"tool": "query_abox"}],
            "failures": [{"tool": "query_abox", "error_code": "validation_error", "repaired": False}],
        },
        {
            "id": "best_selling_track",
            "outcome": "answer",
            "attempts": [{"tool": "query_abox"}],
            "failures": [{"tool": "query_abox", "error_code": "validation_error", "repaired": True}],
        },
        {
            "id": "employees_also_customers",
            "outcome": "answer",
            "attempts": [],
            "failures": [],
        },
    ]

    summary = helper.summarize_records(records)

    assert summary["unrepaired_question_ids"] == ["highest_sales_month"]
    assert summary["wound_down_question_ids"] == ["highest_sales_month"]
    assert summary["question_failure_modes"] == [
        {"id": "highest_sales_month", "failure_modes": [{"tool": "query_abox", "error_code": "validation_error"}]},
        {"id": "best_selling_track", "failure_modes": [{"tool": "query_abox", "error_code": "validation_error"}]},
    ]
    assert summary["terminal_quality_risk_ids"] == ["highest_sales_month"]
