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


def test_load_trace_sessions_accepts_ordered_sessions(tmp_path: Path) -> None:
    helper = _eval_helper()
    path = tmp_path / "sessions.yaml"
    path.write_text(
        "sessions:\n"
        "  - id: investigation\n"
        "    questions:\n"
        "      - id: first\n"
        "        question: Find the customers.\n"
        "      - question: Where did their money go?\n"
        "  - id: separate\n"
        "    questions:\n"
        "      - question: Analyze a different population.\n",
        encoding="utf-8",
    )

    sessions = helper.load_trace_sessions(path)

    assert [(session.id, [question.id for question in session.questions]) for session in sessions] == [
        ("investigation", ["first", "q2"]),
        ("separate", ["q1"]),
    ]


def test_chinook_demo_question_suites_are_loadable() -> None:
    helper = _eval_helper()

    expected = {
        "objective": 30,
        "analysis": 30,
        "boundary": 40,
    }

    assert helper.QUESTION_REGIONS == tuple(expected)
    assert helper.DEFAULT_QUESTIONS_PATH == "examples/chinook/demo_questions.yaml"
    for region, count in expected.items():
        questions = helper.load_trace_questions(helper.DEFAULT_QUESTIONS_PATH, region=region)
        assert len(questions) == count, region
        assert all(question.id for question in questions)
        assert all(question.question for question in questions)

    objective = helper.load_trace_questions(
        helper.default_questions_path("objective"), region="objective"
    )
    assert objective[0].id == "sales_top_countries"
    assert objective[-1].id == "single_customer_countries"
    assert helper.default_questions_path("analysis") == helper.DEFAULT_QUESTIONS_PATH
    assert helper.default_questions_path("boundary") == helper.DEFAULT_QUESTIONS_PATH


def test_later_unrelated_tool_success_is_not_proof_of_repair() -> None:
    helper = _eval_helper()

    failures = helper._failure_records(
        [
            (
                "tool_started",
                {
                    "call_id": "bad",
                    "name": "query_abox",
                    "arguments": {"sql": "SELECT bad.id AS id FROM Bad AS bad LIMIT 1", "parameters": {}},
                },
            ),
            (
                "tool_finished",
                {
                    "call_id": "bad",
                    "name": "query_abox",
                    "result": {"ok": False, "error": {"code": "validation_error", "message": "bad query"}},
                },
            ),
            (
                "tool_started",
                {
                    "call_id": "fixed",
                    "name": "query_abox",
                    "arguments": {"sql": "SELECT a.album_id AS album_id FROM Album AS a LIMIT 1", "parameters": {}},
                },
            ),
            ("tool_finished", {"call_id": "fixed", "name": "query_abox", "result": {"ok": True, "data": {}}}),
        ]
    )

    assert failures == [
        {
            "call_id": "bad",
            "tool": "query_abox",
            "arguments": {"sql": "SELECT bad.id AS id FROM Bad AS bad LIMIT 1", "parameters": {}},
            "error_code": "validation_error",
            "message": "bad query",
            "hint": None,
            "repair_class": None,
            "later_tool_success": True,
            "repaired": False,
        }
    ]


def test_repair_guard_is_reported_separately_from_a_tool_failure() -> None:
    """A controller-blocked call protects capacity; it is not a failed database attempt."""
    helper = _eval_helper()
    events = [
        (
            "tool_started",
            {
                "call_id": "guarded",
                "name": "query_abox",
                "arguments": {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i", "parameters": {}},
            },
        ),
        (
            "tool_finished",
            {
                "call_id": "guarded",
                "name": "query_abox",
                "result": {
                    "ok": False,
                    "error": {
                        "code": "repair_guard",
                        "details": {
                            "repair_class": "strategy_reset_required",
                            "blocked_repair_classes": ["canonical_link_required"],
                        },
                    },
                },
            },
        ),
    ]

    assert helper._failure_records(events) == []
    assert helper._guard_records(events) == [
        {
            "call_id": "guarded",
            "tool": "query_abox",
            "arguments": {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i", "parameters": {}},
            "repair_class": "strategy_reset_required",
            "blocked_repair_classes": ["canonical_link_required"],
        }
    ]

    record = helper._record(
        helper.TraceQuestion("guarded", "guarded query"), "", "answer", [], events
    )
    assert record["failed_tool_calls"] == 0
    assert record["guarded_tool_calls"] == 1
    summary = helper.summarize_records([record])
    assert summary["failed_tool_calls"] == 0
    assert summary["guarded_tool_calls"] == 1
    assert summary["guarded_question_ids"] == ["guarded"]


@pytest.mark.parametrize(("changes", "repaired"), [
    ({"digest": False, "include_refs": True}, True),
    ({"sql": "select c.name as name from Customer as c where c.customer_id = :id"}, True),
    ({"parameters": {"id": 2}}, False),
    ({"parameters": {"id": True}}, False),
    ({"mode": "validate"}, False),
    ({"sql": "SELECT c.customer_id AS id FROM Customer AS c"}, False),
])
def test_repair_evidence_requires_same_normalized_request(changes, repaired):
    helper = _eval_helper()
    arguments = {
        "sql": "SELECT c.name AS name FROM Customer AS c WHERE c.customer_id = :id",
        "parameters": {"id": 1},
    }
    events = [
        ("tool_started", {"call_id": "bad", "name": "query_abox", "arguments": arguments}),
        ("tool_finished", {"call_id": "bad", "name": "query_abox", "result": {
            "ok": False, "error": {"code": "timeout", "message": "timeout"},
        }}),
        ("tool_started", {"call_id": "later", "name": "query_abox", "arguments": {**arguments, **changes}}),
        ("tool_finished", {"call_id": "later", "name": "query_abox", "result": {"ok": True, "data": {}}}),
    ]
    failure = helper._failure_records(events)[0]
    assert failure["later_tool_success"] is True
    assert failure["repaired"] is repaired


@pytest.mark.parametrize(("tool", "arguments"), [
    ("retired_tool", {}),
    ("query_abox", {"query": {"sql": "SELECT 1"}}),
])
def test_failure_reporting_survives_arguments_rejected_before_dispatch(tool, arguments):
    helper = _eval_helper()
    events = [
        ("tool_started", {"call_id": "bad", "name": tool, "arguments": arguments}),
        ("tool_finished", {"call_id": "bad", "name": tool, "result": {
            "ok": False, "error": {"code": "validation_error", "message": "invalid arguments"},
        }}),
    ]
    failure = helper._failure_records(events)[0]
    assert failure["repaired"] is False
    assert failure["later_tool_success"] is False


def test_demo_trace_report_records_tool_failures_and_actual_repair(service) -> None:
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
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT nope.id AS id FROM Nope AS nope LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ],
                    call_id="call_bad",
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT a.album_id AS album_id FROM Album AS a LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ],
                    call_id="call_fixed",
                ),
            )
        if calls == 3:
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
    assert first["tool_calls"] == 2
    assert first["failed_tool_calls"] == 1
    assert first["repaired_tool_calls"] == 0
    assert first["failures"] == [
        {
            "call_id": "call_bad",
            "tool": "query_abox",
            "arguments": {
                "sql": "SELECT nope.id AS id FROM Nope AS nope LIMIT 1",
                "parameters": {},
                "mode": "validate",
            },
            "error_code": "validation_error",
            "message": "Modeled SQL references unknown semantic Model 'Nope'.",
            "hint": "Use an exact Model name returned by T-Box recall or get_ontology_entity; "
            "never use a physical table name.",
            "repair_class": None,
            "later_tool_success": True,
            "repaired": False,
        }
    ]

    second = records[1]
    assert second["tool_calls"] == 0
    assert second["failed_tool_calls"] == 0
    assert second["failures"] == []


def test_demo_trace_summary_lists_every_public_tool_and_counts_actual_repairs(service) -> None:
    helper = _eval_helper()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1",
                        "parameters": {},
                    }}],
                    call_id="call_bad",
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT a.title AS title FROM Album AS a LIMIT 1",
                        "parameters": {},
                    }}],
                    call_id="call_fixed",
                ),
            )
        return httpx.Response(200, json=_content_response("Done."))

    chat = ChatClient(
        "https://example.com/v1",
        "sk-test",
        "qwen-test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    records = helper.run_demo_trace([{"id": "q1", "question": "repair"}], service, chat)
    summary = helper.summarize_records(records)

    assert [item["tool"] for item in summary["tools"]] == [
        "find_ontology_entities",
        "get_ontology_entity",
        "get_modeled_sql_recipe",
        "query_abox",
        "invoke_action",
        "find_entity_paths",
        "inspect_abox",
        "find_properties",
        "list_ontology_entities",
    ]
    assert next(item for item in summary["tools"] if item["tool"] == "query_abox") == {
        "tool": "query_abox",
        "calls": 2,
        "failures": 1,
        "repairs": 0,
    }


def test_demo_trace_summary_groups_failures_by_repair_class() -> None:
    helper = _eval_helper()

    summary = helper.summarize_records(
        [
            {
                "id": "q1",
                "outcome": "answer",
                "attempts": [{"tool": "query_abox", "ok": False}, {"tool": "query_abox", "ok": True}],
                "failures": [
                    {
                        "tool": "query_abox",
                        "error_code": "validation_error",
                        "repair_class": "projection_alias_required",
                        "repaired": True,
                    }
                ],
            },
            {
                "id": "q2",
                "outcome": "answer_after_turn_budget",
                "attempts": [{"tool": "inspect_abox", "ok": False}],
                "failures": [
                    {
                        "tool": "inspect_abox",
                        "error_code": "validation_error",
                        "repair_class": "expression_property_values_unsupported",
                        "repaired": False,
                    }
                ],
            },
        ]
    )

    assert summary["repair_classes"] == [
        {"repair_class": "expression_property_values_unsupported", "failures": 1, "repairs": 0},
        {"repair_class": "projection_alias_required", "failures": 1, "repairs": 1},
    ]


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


def test_write_json_report_contains_records_and_summary(tmp_path: Path) -> None:
    helper = _eval_helper()
    path = tmp_path / "report.json"
    records = [{"id": "q1", "question": "one", "attempts": [], "failures": []}]

    helper.write_json_report(
        path,
        helper.build_report(
            records,
            suite="objective",
            questions_path="examples/chinook/demo_questions.yaml",
            tbox="examples/chinook/tbox.yaml",
        ),
    )

    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["suite"] == "objective"
    assert report["format_version"] == 2
    assert report["questions_path"] == "examples/chinook/demo_questions.yaml"
    assert report["records"] == records
    assert len(report["summary"]["tools"]) == 9


def test_record_and_summary_include_measured_usage_and_durations() -> None:
    helper = _eval_helper()
    question = helper.TraceQuestion("q1", "one")
    events = [
        ("tool_started", {"call_id": "call_1", "name": "query_abox", "arguments": {}}),
        ("tool_finished", {"call_id": "call_1", "name": "query_abox", "result": {"ok": True}}),
    ]
    timed_events = [
        helper.TimedTraceEvent(events[0][0], events[0][1], 10.0),
        helper.TimedTraceEvent(events[1][0], events[1][1], 10.125),
    ]
    chat_calls = [
        helper.ChatCallMeasurement(
            elapsed_ms=250.0,
            usage=helper.ChatUsage(prompt_tokens=11, completion_tokens=7, total_tokens=18),
        ),
        helper.ChatCallMeasurement(elapsed_ms=125.0, usage=None),
    ]

    record = helper._record(
        question,
        "answer",
        "answer",
        [],
        events,
        wall_ms=500.0,
        chat_calls=chat_calls,
        timed_events=timed_events,
    )
    performance = record["performance"]

    assert performance["wall_ms"] == 500.0
    assert performance["llm"]["reported_usage_calls"] == 1
    assert performance["llm"]["usage_unavailable_calls"] == 1
    assert performance["llm"]["token_usage"]["total_tokens"] == 18
    assert performance["llm"]["latency_ms"]["p95"] == 250.0
    assert performance["tools"]["call_details"] == [
        {"call_id": "call_1", "tool": "query_abox", "elapsed_ms": 125.0, "ok": True}
    ]

    summary = helper.summarize_records([record])["performance"]
    assert summary["llm"]["requests"] == 2
    assert summary["llm"]["usage_unavailable_calls"] == 1
    assert summary["tools"]["by_tool"] == [
        {
            "tool": "query_abox",
            "latency_ms": {"count": 1, "sum": 125.0, "p50": 125.0, "p95": 125.0, "max": 125.0},
        }
    ]


def test_chinook_eval_shell_script_exposes_help() -> None:
    result = subprocess.run(
        ["bash", "examples/chinook/eval-demo.sh", "--help"],
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0
    assert "Run demo questions" in result.stdout
    assert "--suite" in result.stdout
    assert "objective" in result.stdout
    assert "analysis" in result.stdout
    assert "boundary" in result.stdout
    assert "--json" in result.stdout
    assert "--jsonl" not in result.stdout
    assert "--sessions" in result.stdout


def test_chinook_eval_defaults_to_example_local_json_report() -> None:
    helper = _eval_helper()

    args = helper.build_parser().parse_args([])

    assert Path(args.json) == Path(helper.__file__).resolve().with_name("eval-report.json")


def test_demo_trace_sessions_preserve_context_within_a_session_and_isolate_sessions(service) -> None:
    helper = _eval_helper()
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json=_content_response("done"))

    chat = ChatClient(
        "https://example.com/v1",
        "sk-test",
        "qwen-test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    records = helper.run_demo_trace_sessions(
        [
            {"id": "investigation", "questions": [
                {"id": "first", "question": "Find the customers."},
                {"id": "follow_up", "question": "Where did their money go?"},
            ]},
            {"id": "isolated", "questions": [
                {"id": "separate", "question": "Analyze a different population."},
            ]},
        ],
        service,
        chat,
    )

    assert [(record["session_id"], record["session_question_index"]) for record in records] == [
        ("investigation", 1), ("investigation", 2), ("isolated", 1),
    ]
    second_contents = [message["content"] for message in requests[1]["messages"]]
    assert "Find the customers." in second_contents
    assert "Where did their money go?" in second_contents
    third_contents = [message["content"] for message in requests[2]["messages"]]
    assert "Analyze a different population." in third_contents
    assert "Find the customers." not in third_contents


def test_record_enricher_adds_evaluation_only_fields() -> None:
    helper = _eval_helper()
    question = helper.TraceQuestion("q1", "one")
    events = [
        ("tool_finished", {"call_id": "call_1", "name": "query_abox", "result": {"ok": True}})
    ]

    record = helper._record(
        question,
        "answer",
        "answer",
        [],
        events,
        record_enricher=lambda received_question, received_events: {
            "result_equivalence": {
                "status": "match",
                "question_id": received_question.id,
                "event_count": len(received_events),
            }
        },
    )

    assert record["result_equivalence"] == {
        "status": "match",
        "question_id": "q1",
        "event_count": 1,
    }
