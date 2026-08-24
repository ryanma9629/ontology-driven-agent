"""Demo trace batch report tests."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from oda.agent import ChatClient
from oda.agent.demo_trace import load_trace_questions, run_demo_trace, write_jsonl
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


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
    path = tmp_path / "questions.yaml"
    path.write_text(
        "questions:\n"
        "  - id: q1\n"
        "    question: What is the best-selling album?\n"
        "  - question: Does track duration appear to affect sales?\n",
        encoding="utf-8",
    )

    questions = load_trace_questions(path)

    assert [(question.id, question.question) for question in questions] == [
        ("q1", "What is the best-selling album?"),
        ("q2", "Does track duration appear to affect sales?"),
    ]


def test_chinook_demo_questions_file_is_loadable() -> None:
    questions = load_trace_questions("examples/chinook/demo_questions.yaml")

    assert len(questions) == 30
    assert questions[0].id == "sales_top_countries"
    assert questions[-1].id == "single_customer_countries"


def test_demo_trace_report_records_tool_failures_and_recovery(service) -> None:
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

    records = run_demo_trace(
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


def test_write_jsonl_writes_one_record_per_line(tmp_path: Path) -> None:
    path = tmp_path / "trace.jsonl"
    write_jsonl(
        path,
        [
            {"id": "q1", "question": "one", "failed_tool_calls": 0},
            {"id": "q2", "question": "two", "failed_tool_calls": 1},
        ],
    )

    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert [row["id"] for row in rows] == ["q1", "q2"]
