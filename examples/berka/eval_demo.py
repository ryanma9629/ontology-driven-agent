"""Berka evaluation entry point sharing the reference demo trace collector.

The collector records observable tool failures, repairs, latency, and provider
usage. It does not judge the factual correctness of an LLM answer.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


def _load_shared_evaluator():
    source = Path(__file__).resolve().parents[1] / "chinook" / "eval_demo.py"
    spec = importlib.util.spec_from_file_location("berka_shared_demo_evaluator", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)

    module.EVALUATION_EXAMPLE = "Berka"
    module.EVALUATION_SLUG = "berka"
    module.DEFAULT_TBOX_PATH = "examples/berka/tbox.yaml"
    module.DEFAULT_QUESTIONS_PATH = "examples/berka/demo_questions.yaml"
    module.DEFAULT_REPORT_PATH = Path("examples/berka/eval-report.json")
    module.QUESTION_REGIONS = ("objective", "analysis")
    module.OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS = {
        "loan_performance_distribution": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
        "historically_recorded_problem_loans": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
        "cash_flow_direction_distribution": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
    }
    return module


_SHARED = _load_shared_evaluator()

# The names below form the example's public, importable evaluation interface.
EVALUATION_EXAMPLE = _SHARED.EVALUATION_EXAMPLE
EVALUATION_SLUG = _SHARED.EVALUATION_SLUG
DEFAULT_TBOX_PATH = _SHARED.DEFAULT_TBOX_PATH
DEFAULT_QUESTIONS_PATH = _SHARED.DEFAULT_QUESTIONS_PATH
DEFAULT_REPORT_PATH = _SHARED.DEFAULT_REPORT_PATH
QUESTION_REGIONS = _SHARED.QUESTION_REGIONS
OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS = _SHARED.OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS
load_trace_questions = _SHARED.load_trace_questions
default_questions_path = _SHARED.default_questions_path
build_parser = _SHARED.build_parser
main = _SHARED.main


if __name__ == "__main__":
    raise SystemExit(main())
