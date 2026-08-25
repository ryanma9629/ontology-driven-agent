"""Demo trace batch report tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
import importlib.util

import httpx
import pytest

from oda.agent import ChatClient
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


def _eval_helper():
    path = Path("examples/chinook/eval_demo.py")
    spec = importlib.util.spec_from_file_location("chinook_eval_demo", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


def _tool_call_response(tool_calls, call_id="call_1") -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": tool_call["name"],
                                "arguments": json.dumps(tool_call["arguments"]),
                            },
                        }
                        for tool_call in tool_calls
                    ],
                }
            }
        ]
    }


def _content_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text, "tool_calls": None}}]}


def test_load_trace_questions_accepts_simple_yaml(tmp_path: Path) -> None:
    helper = _eval_helper()
    path = tmp_path / "questions.yaml"
    path.write_text(
        "questions:\n"
        "  - id: q1\n"
        "    question: What is the best-selling album?\n"
        "  - question: Does track duration appear to affect sales?\n",
        encoding="utf-8",
    )

    questions = helper.load_trace_questions(path)

    assert [(question.id, question.question) for question in questions] == [
        ("q1", "What is the best-selling album?"),
        ("q2", "Does track duration appear to affect sales?"),
    ]


def test_chinook_demo_question_suites_are_loadable() -> None:
    helper = _eval_helper()

    expected = {
        "objective": ("examples/chinook/demo_questions_objective.yaml", 30),
        "analysis": ("examples/chinook/demo_questions_analysis.yaml", 30),
        "boundary": ("examples/chinook/demo_questions_boundary.yaml", 40),
    }

    assert helper.QUESTION_SUITES == {name: path for name, (path, _) in expected.items()}
    for suite, (path, count) in expected.items():
        questions = helper.load_trace_questions(path)
        assert len(questions) == count, suite
        assert all(question.id for question in questions)
        assert all(question.question for question in questions)

    objective = helper.load_trace_questions(helper.default_questions_path("objective"))
    assert objective[0].id == "sales_top_countries"
    assert objective[-1].id == "single_customer_countries"
    assert helper.default_questions_path("analysis") == "examples/chinook/demo_questions_analysis.yaml"
    assert helper.default_questions_path("boundary") == "examples/chinook/demo_questions_boundary.yaml"


def test_demo_trace_report_records_tool_failures_and_recovery(service) -> None:
    helper = _eval_helper()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_ontology",
                            "arguments": {"query": {"select": "Nope"}},
                        }
                    ],
                    call_id="call_bad",
                ),
            )
        if calls == 2:
            return httpx.Response(200, json=_content_response("Recovered answer."))
        return httpx.Response(200, json=_content_response("Plain answer."))

    chat = ChatClient(
        "https://example.com/v1",
        "sk-test",
        "qwen-test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    records = helper.run_demo_trace(
        [
            {"id": "bad_then_recovered", "question": "bad then recover"},
            {"id": "plain", "question": "plain"},
        ],
        service,
        chat,
    )

    assert len(records) == 2
    first = records[0]
    assert first["id"] == "bad_then_recovered"
    assert first["outcome"] == "answer"
    assert first["answer"] == "Recovered answer."
    assert first["tool_calls"] == 1
    assert first["failed_tool_calls"] == 1
    assert first["recovered_tool_calls"] == 1
    assert first["fatal_tool_calls"] == 0
    assert first["failures"] == [
        {
            "call_id": "call_bad",
            "tool": "query_ontology",
            "arguments": {"query": {"select": "Nope"}},
            "error_code": "unknown_concept",
            "message": "unknown object type 'Nope'",
            "hint": (
                "Use recall_ontology, list_concepts, or property_lookup to find "
                "the exact T-Box concept/property name, then retry query_ontology "
                "with that name."
            ),
            "status": "recovered",
        }
    ]

    second = records[1]
    assert second["tool_calls"] == 0
    assert second["failed_tool_calls"] == 0
    assert second["failures"] == []


def test_demo_trace_reports_per_question_progress(service) -> None:
    helper = _eval_helper()
    lines: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_content_response("done"))

    chat = ChatClient(
        "https://example.com/v1",
        "sk-test",
        "qwen-test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    helper.run_demo_trace(
        [
            {"id": "q1", "question": "first"},
            {"id": "q2", "question": "second"},
        ],
        service,
        chat,
        progress=lines.append,
    )

    assert lines == [
        "→ [1/2] q1: first",
        "  ✓ q1: outcome=answer tool_calls=0 failed=0",
        "→ [2/2] q2: second",
        "  ✓ q2: outcome=answer tool_calls=0 failed=0",
    ]


def test_write_jsonl_writes_one_record_per_line(tmp_path: Path) -> None:
    helper = _eval_helper()
    path = tmp_path / "trace.jsonl"
    helper.write_jsonl(
        path,
        [
            {"id": "q1", "question": "one", "failed_tool_calls": 0},
            {"id": "q2", "question": "two", "failed_tool_calls": 1},
        ],
    )

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["id"] for row in rows] == ["q1", "q2"]


def test_chinook_eval_shell_script_exposes_help() -> None:
    result = subprocess.run(
        ["bash", "examples/chinook/eval-demo.sh", "--help"],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "Run Chinook demo questions" in result.stdout
    assert "--suite" in result.stdout
    assert "objective" in result.stdout
    assert "analysis" in result.stdout
    assert "boundary" in result.stdout
    assert "--jsonl" in result.stdout
