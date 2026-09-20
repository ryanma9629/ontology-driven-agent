"""Unit coverage for BIRD financial result-equivalence evaluation."""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from decimal import Decimal
from pathlib import Path

import pytest
import yaml


def _helper():
    path = Path("examples/bird-mini/financial/eval_results.py")
    spec = importlib.util.spec_from_file_location("bird_financial_eval", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_load_cases_requires_complete_source_aligned_financial_manifest(tmp_path: Path) -> None:
    helper = _helper()
    cases = []
    questions = []
    gold_lines = []
    for index in range(32):
        question_id = str(index + 1)
        sql = f"SELECT {index} AS n"
        cases.append({"question_id": question_id, "source_index": index, "scope": "in_scope"})
        questions.append({"question_id": index + 1, "db_id": "financial", "question": f"Question {index}", "SQL": sql})
        gold_lines.append(f"{sql}\tfinancial")
    manifest = tmp_path / "manifest.yaml"
    questions_path = tmp_path / "questions.json"
    gold_path = tmp_path / "gold.sql"
    manifest.write_text(yaml.safe_dump({"cases": cases}, sort_keys=False), encoding="utf-8")
    questions_path.write_text(json.dumps(questions), encoding="utf-8")
    gold_path.write_text("\n".join(gold_lines) + "\n", encoding="utf-8")

    loaded = helper.load_financial_cases(
        manifest_path=manifest, questions_path=questions_path, gold_path=gold_path
    )

    assert len(loaded) == 32
    assert loaded[0].question_id == "1"
    assert loaded[-1].gold_sql == "SELECT 31 AS n"


def test_gold_order_mode_rejects_ambiguous_and_non_read_only_sql() -> None:
    helper = _helper()

    assert helper._gold_comparison_mode("SELECT 1") == ("unordered_multiset", None)
    assert helper._gold_comparison_mode("SELECT 1 ORDER BY 1") == ("ordered", None)
    assert helper._gold_comparison_mode("SELECT 1 LIMIT 1") == (None, "gold_ambiguous_order")
    assert helper._gold_comparison_mode("DELETE FROM account") == (None, "gold_not_read_only")


def test_result_comparison_preserves_duplicates_order_and_numeric_tolerance() -> None:
    helper = _helper()
    expected = helper._canonical_rows([(Decimal("1.0000000000"), "a"), (2, "a"), (2, "a")])
    same_unordered = helper._canonical_rows([(2, "a"), (Decimal("1.0000000005"), "a"), (2, "a")])
    missing_duplicate = helper._canonical_rows([(2, "a"), (Decimal("1"), "a")])

    assert helper.rows_equivalent(expected, same_unordered, "unordered_multiset")
    assert not helper.rows_equivalent(expected, missing_duplicate, "unordered_multiset")
    assert not helper.rows_equivalent(expected, same_unordered, "ordered")


def test_last_complete_execute_query_is_selected_from_trace_events() -> None:
    helper = _helper()
    events = [
        (
            "tool_started",
            {"call_id": "validate", "name": "query_abox", "arguments": {"mode": "validate", "sql": "SELECT 1"}},
        ),
        ("tool_finished", {"call_id": "validate", "name": "query_abox", "result": {"ok": True, "data": {}}}),
        (
            "tool_started",
            {"call_id": "truncated", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 2"}},
        ),
        (
            "tool_finished",
            {"call_id": "truncated", "name": "query_abox", "result": {"ok": True, "data": {"items": [], "truncated": True}}},
        ),
        (
            "tool_started",
            {"call_id": "answer", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 3"}},
        ),
        (
            "tool_finished",
            {
                "call_id": "answer", "name": "query_abox",
                "result": {
                    "ok": True,
                    "data": {
                        "items": [{"total": 3}], "truncated": False,
                        "metadata": {"columns": [{"name": "total", "type": "int"}]},
                    },
                },
            },
        ),
    ]

    candidate = helper._candidate_from_events(events)

    assert candidate.status == "candidate"
    assert candidate.modeled_sql == "SELECT 3"
    assert candidate.row_count == 1
    assert candidate.rows == ((('number', Decimal("3")),),)


def test_later_truncated_execute_invalidates_earlier_exploration_candidate() -> None:
    helper = _helper()
    events = [
        (
            "tool_started",
            {"call_id": "explore", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}},
        ),
        (
            "tool_finished",
            {"call_id": "explore", "name": "query_abox", "result": {"ok": True, "data": {"items": [{"value": 1}], "truncated": False, "metadata": {"columns": [{"name": "value", "type": "int"}]}}}},
        ),
        (
            "tool_started",
            {"call_id": "truncated", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 2"}},
        ),
        (
            "tool_finished",
            {"call_id": "truncated", "name": "query_abox", "result": {"ok": True, "data": {"items": [], "truncated": True}}},
        ),
    ]

    candidate = helper._candidate_from_events(events)

    assert candidate.status == "unscorable_truncated"


def test_authored_limit_keeps_complete_candidate_despite_row_limit_marker() -> None:
    helper = _helper()
    events = [
        (
            "tool_started",
            {
                "call_id": "top-nine",
                "name": "query_abox",
                "arguments": {
                    "mode": "execute",
                    "sql": (
                        "SELECT district.name AS district_name "
                        "FROM District AS district "
                        "ORDER BY district.name LIMIT 9"
                    ),
                },
            },
        ),
        (
            "tool_finished",
            {
                "call_id": "top-nine",
                "name": "query_abox",
                "result": {
                    "ok": True,
                    "data": {
                        "items": [{"district_name": "A"}],
                        "truncated": True,
                        "metadata": {
                            "columns": [{"name": "district_name", "type": "text"}],
                            "effective_limit": 9,
                            "truncation_reasons": ["row_limit"],
                        },
                    },
                },
            },
        ),
    ]

    candidate = helper._candidate_from_events(events)

    assert candidate.status == "candidate"
    assert candidate.row_count == 1


def test_enricher_and_summary_distinguish_out_of_scope_and_match() -> None:
    helper = _helper()
    in_scope = helper.EvaluationCase("1", 0, "q1", "SELECT 1", "in_scope", None)
    out_scope = helper.EvaluationCase("2", 1, "q2", "SELECT 2", "out_of_scope", "semantic gap")
    gold_rows = helper._canonical_rows([(1,)])
    gold = {"1": helper.GoldResult("valid", "unordered_multiset", gold_rows, "gold", 1), "2": helper.GoldResult("valid")}
    enrich = helper.build_result_enricher([in_scope, out_scope], gold)
    answer_events = [
        ("tool_started", {"call_id": "answer", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT a.id AS id FROM A AS a"}}),
        ("tool_finished", {"call_id": "answer", "name": "query_abox", "result": {"ok": True, "data": {"items": [{"id": 1}], "truncated": False, "metadata": {"columns": [{"name": "id", "type": "int"}]}}}}),
    ]
    matched = enrich(helper._SHARED.TraceQuestion("1", "q1"), answer_events)["result_equivalence"]
    excluded = enrich(helper._SHARED.TraceQuestion("2", "q2"), [])["result_equivalence"]

    assert matched["status"] == "match"
    assert excluded["status"] == "out_of_scope"
    summary = helper.summarize_result_equivalence(
        [in_scope, out_scope], gold,
        [{"id": "1", "result_equivalence": matched}, {"id": "2", "result_equivalence": excluded}],
    )
    assert summary["result_equivalence_rate"] == 1.0
    assert summary["tbox_coverage"] == {"in_scope": 1, "rate": 0.5}


def test_shared_trace_summary_exposes_tool_and_token_metrics() -> None:
    helper = _helper()
    records = [
        {
            "id": "1",
            "outcome": "answer_after_turn_budget",
            "attempts": [{"tool": "query_abox"}],
            "failures": [
                {"tool": "query_abox", "error_code": "validation_error", "repaired": True}
            ],
            "guarded_calls": [],
            "performance": {
                "wall_ms": 12.0,
                "llm": {
                    "calls": [{"elapsed_ms": 5.0, "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5, "cached_prompt_tokens": 0, "reasoning_tokens": 0}}],
                },
                "tools": {"call_details": [{"tool": "query_abox", "elapsed_ms": 4.0}]},
            },
        }
    ]

    summary = helper._SHARED.summarize_records(records)

    assert summary["failed_tool_calls"] == 1
    assert summary["repaired_tool_calls"] == 1
    assert summary["answer_after_turn_budget_question_ids"] == ["1"]
    assert summary["performance"]["llm"]["token_usage"]["total_tokens"] == 5
    assert summary["performance"]["tools"]["sum_elapsed_ms"] == 4.0


def test_financial_regression_matrix_keeps_result_statuses_distinct() -> None:
    helper = _helper()
    ids = helper.FINANCIAL_REGRESSION_CASE_IDS
    manifest = yaml.safe_load(Path("examples/bird-mini/financial/eval_manifest.yaml").read_text(encoding="utf-8"))
    in_scope_ids = {
        str(case["question_id"])
        for case in manifest["cases"]
        if case["scope"] == "in_scope"
    }
    assert set(ids.values()) <= in_scope_ids
    cases = [
        helper.EvaluationCase(ids["fanout"], 0, "fanout", "SELECT 1", "in_scope", None),
        helper.EvaluationCase(ids["percentage"], 1, "percentage", "SELECT 2", "in_scope", None),
        helper.EvaluationCase(ids["top_n"], 2, "top n", "SELECT 3 ORDER BY 1", "in_scope", None),
        helper.EvaluationCase(ids["truncated_evidence"], 3, "truncated", "SELECT 4", "in_scope", None),
    ]
    gold = {
        ids["fanout"]: helper.GoldResult(
            "valid", "unordered_multiset", helper._canonical_rows([(2,)]), "fanout", 1
        ),
        ids["percentage"]: helper.GoldResult(
            "valid", "unordered_multiset", helper._canonical_rows([(Decimal("50"),)]), "percentage", 1
        ),
        ids["top_n"]: helper.GoldResult(
            "valid", "ordered", helper._canonical_rows([("A",), ("B",)]), "top-n", 2
        ),
        ids["truncated_evidence"]: helper.GoldResult(
            "valid", "unordered_multiset", helper._canonical_rows([(3,)]), "truncated", 1
        ),
    }
    complete = lambda call_id, sql, value: [
        ("tool_started", {"call_id": call_id, "name": "query_abox", "arguments": {"mode": "execute", "sql": sql}}),
        ("tool_finished", {"call_id": call_id, "name": "query_abox", "result": {"ok": True, "data": {"items": [{"value": value}], "truncated": False, "metadata": {"columns": [{"name": "value", "type": "decimal"}]}}}}),
    ]
    truncated = [
        ("tool_started", {"call_id": "truncated", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 4"}}),
        ("tool_finished", {"call_id": "truncated", "name": "query_abox", "result": {"ok": True, "data": {"items": [], "truncated": True}}}),
    ]
    enrich = helper.build_result_enricher(cases, gold)
    records = [
        {"id": ids["fanout"], **enrich(helper._SHARED.TraceQuestion(ids["fanout"], "fanout"), complete("fanout", "SELECT 1", 2))},
        {"id": ids["percentage"], **enrich(helper._SHARED.TraceQuestion(ids["percentage"], "percentage"), complete("percentage", "SELECT 2", 25))},
        {"id": ids["top_n"], **enrich(helper._SHARED.TraceQuestion(ids["top_n"], "top n"), [])},
        {"id": ids["truncated_evidence"], **enrich(helper._SHARED.TraceQuestion(ids["truncated_evidence"], "truncated"), truncated)},
    ]

    summary = helper.summarize_result_equivalence(cases, gold, records)

    assert summary["status_counts"] == {
        "match": 1,
        "no_candidate_query": 1,
        "unscorable_truncated": 1,
        "wrong_result": 1,
    }


def test_financial_regression_cases_preflight_pinned_bird_assets() -> None:
    """The four regression representatives remain aligned to BIRD's sources."""
    dsn = os.environ.get("ODA_BIRD_MINI_DSN")
    assets = Path("examples/bird-mini/assets")
    if not dsn or not (assets / "mini_dev_postgresql.json").is_file():
        pytest.skip("requires local BIRD Mini-Dev assets and ODA_BIRD_MINI_DSN")

    helper = _helper()
    case_ids = set(helper.FINANCIAL_REGRESSION_CASE_IDS.values())
    cases = [
        case for case in helper.load_financial_cases()
        if case.question_id in case_ids
    ]

    assert {case.question_id for case in cases} == case_ids
    assert all(case.scope == "in_scope" for case in cases)
    assert "female average salary" in next(
        case.question for case in cases if case.question_id == "92"
    ).lower()
    assert "percentage" in next(
        case.question for case in cases if case.question_id == "117"
    ).lower()
    assert "top nine" in next(
        case.question for case in cases if case.question_id == "128"
    ).lower()
    assert "percentage" in next(
        case.question for case in cases if case.question_id == "186"
    ).lower()

    results = helper.preflight_gold_cases(cases, dsn)

    assert {case_id: result.status for case_id, result in results.items()} == {
        case.question_id: "valid" for case in cases
    }
