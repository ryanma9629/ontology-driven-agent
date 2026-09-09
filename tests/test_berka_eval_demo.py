"""Public behavior of the Berka demo-evaluation entry point."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _eval_helper():
    path = Path("examples/berka/eval_demo.py")
    spec = importlib.util.spec_from_file_location("berka_eval_demo", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_berka_eval_defaults_to_its_two_chinese_question_suites() -> None:
    helper = _eval_helper()

    assert helper.DEFAULT_QUESTIONS_PATH == "examples/berka/demo_questions.yaml"
    assert helper.QUESTION_REGIONS == ("objective", "analysis")
    assert helper.DEFAULT_TBOX_PATH == "examples/berka/tbox.yaml"
    assert helper.DEFAULT_REPORT_PATH == Path("examples/berka/eval-report.json")

    for suite in helper.QUESTION_REGIONS:
        questions = helper.load_trace_questions(helper.default_questions_path(suite), region=suite)
        assert len(questions) == 30
        assert all(question.id and question.question for question in questions)

    parser = helper.build_parser()
    assert parser.prog == "examples/berka/eval-demo.sh"
    assert "bundled Berka questions file" in parser.format_help()


def test_berka_eval_tracks_terminal_quality_for_key_objective_questions() -> None:
    helper = _eval_helper()

    assert helper.OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS == {
        "loan_performance_distribution": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
        "historically_recorded_problem_loans": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
        "cash_flow_direction_distribution": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
    }
