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


def test_cli_refuses_to_rewrite_legacy_report_before_running(tmp_path: Path, capsys) -> None:
    helper = _helper()
    report = tmp_path / "old-report.json"
    original = '{"format_version": 1, "records": []}'
    report.write_text(original, encoding="utf-8")

    assert helper.main(["--json", str(report), "--manifest", str(tmp_path / "missing.yaml")]) == 1
    assert "refusing to overwrite legacy report" in capsys.readouterr().err
    assert report.read_text(encoding="utf-8") == original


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


def test_only_explicit_final_evidence_is_selected_from_multiple_executions() -> None:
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
        ("final_evidence_query", {"call_id": "answer"}),
        ("tool_started", {"call_id": "later", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 4"}}),
        ("tool_finished", {"call_id": "later", "name": "query_abox", "result": {"ok": True, "data": {"items": [{"total": 4}], "truncated": False, "metadata": {"columns": [{"name": "total"}]}}}}),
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

    assert candidate.status == "missing_final_evidence"


@pytest.mark.parametrize("marker,expected", [
    (None, "missing_final_evidence"),
    ("unknown", "unknown_final_evidence"),
    ("validate", "final_evidence_preflight"),
    ("failed", "final_evidence_execution_failed"),
    ("authorization", "final_evidence_authorization_rejected"),
    ("guarded", "final_evidence_guarded"),
    ("truncated", "final_evidence_truncated"),
])
def test_invalid_final_evidence_markers_keep_distinct_statuses(marker, expected) -> None:
    helper = _helper()
    events = [
        ("tool_started", {"call_id": "validate", "name": "query_abox", "arguments": {"mode": "validate", "sql": "SELECT 1"}}),
        ("tool_finished", {"call_id": "validate", "name": "query_abox", "result": {"ok": True, "data": {}}}),
        ("tool_started", {"call_id": "failed", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}}),
        ("tool_finished", {"call_id": "failed", "name": "query_abox", "result": {"ok": False, "error": {"code": "db_error"}}}),
        ("tool_started", {"call_id": "authorization", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}}),
        ("tool_finished", {"call_id": "authorization", "name": "query_abox", "result": {"ok": False, "error": {"code": "preflight_authorization_rejected"}}}),
        ("tool_started", {"call_id": "guarded", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}}),
        ("tool_finished", {"call_id": "guarded", "name": "query_abox", "result": {"ok": False, "error": {"code": "repair_guard"}}}),
        ("tool_started", {"call_id": "truncated", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}}),
        ("tool_finished", {"call_id": "truncated", "name": "query_abox", "result": {"ok": True, "data": {"items": [], "truncated": True}}}),
    ]
    if marker is not None:
        events.append(("final_evidence_query", {"call_id": marker}))
    assert helper._candidate_from_events(events).status == expected


def test_multi_query_prose_answer_is_recorded_without_scoring_as_match() -> None:
    helper = _helper()
    case = helper.EvaluationCase("1", 0, "q1", "SELECT 1", "in_scope", None)
    gold = {"1": helper.GoldResult("valid", "unordered_multiset", helper._canonical_rows([(1,)]), "gold", 1)}
    events = []
    for call_id in ("part_1", "part_2"):
        events.extend([
            ("tool_started", {"call_id": call_id, "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 1"}}),
            ("tool_finished", {"call_id": call_id, "name": "query_abox", "result": {"ok": True, "data": {"items": [{"value": 1}], "truncated": False, "metadata": {"columns": [{"name": "value"}]}}}}),
        ])
    events.append(("final_evidence_missing", {"outcome": "answer"}))
    result = helper.build_result_enricher([case], gold)(helper._SHARED.TraceQuestion("1", "q1"), events)["result_equivalence"]
    assert result["status"] == "missing_final_evidence"
    assert result["answer_from_multiple_queries"] is True
    assert result["multi_query_text_answer_review"] is True


def test_summary_separates_final_completion_authorization_backend_and_guards() -> None:
    helper = _helper()
    cases = [helper.EvaluationCase(str(i), i, f"q{i}", "SELECT 1", "in_scope", None) for i in range(1, 5)]
    gold = {case.question_id: helper.GoldResult("valid", "unordered_multiset", helper._canonical_rows([(1,)]), "gold", 1) for case in cases}
    records = [
        {"id": "1", "result_equivalence": {"status": "match"}, "failures": [], "guarded_calls": []},
        {"id": "2", "result_equivalence": {"status": "missing_final_evidence"}, "failures": [{"tool": "query_abox", "error_code": "preflight_authorization_rejected"}], "guarded_calls": []},
        {"id": "3", "result_equivalence": {"status": "final_evidence_execution_failed"}, "failures": [{"tool": "query_abox", "error_code": "db_error"}], "guarded_calls": [{"tool": "query_abox"}]},
        {"id": "4", "result_equivalence": {"status": "wrong_result", "answer_from_multiple_queries": True}, "failures": [], "guarded_calls": []},
    ]
    summary = helper.summarize_result_equivalence(cases, gold, records)
    assert summary["final_evidence_completion_rate"] == 0.5
    assert summary["result_equivalence_rate"] == 0.25
    assert summary["failure_categories"] == {
        "authorization_rejections": 1,
        "backend_execution_failures": 1,
        "repair_guards": 1,
        "incomplete_final_evidence": 2,
        "wrong_results": 1,
        "multi_query_text_answers": 1,
        "multi_query_text_answer_review_cases": 0,
    }
    assert summary["record_scope"] == "latest_run_per_question"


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
        ("final_evidence_query", {"call_id": "top-nine"}),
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
        ("final_evidence_query", {"call_id": "answer"}),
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
        ("final_evidence_query", {"call_id": call_id}),
    ]
    truncated = [
        ("tool_started", {"call_id": "truncated", "name": "query_abox", "arguments": {"mode": "execute", "sql": "SELECT 4"}}),
        ("tool_finished", {"call_id": "truncated", "name": "query_abox", "result": {"ok": True, "data": {"items": [], "truncated": True}}}),
        ("final_evidence_query", {"call_id": "truncated"}),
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
        "missing_final_evidence": 1,
        "final_evidence_truncated": 1,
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
