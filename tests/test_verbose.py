"""Tests for the single-level CLI trace printer."""

from __future__ import annotations

import io

from oda.agent import TracePrinter


def test_trace_printer_shows_compact_lifecycle_summaries() -> None:
    out = io.StringIO()
    trace = TracePrinter(stream=out)

    trace(
        "chat_request",
        {
            "message_count": 2,
            "system_messages_omitted": 1,
            "estimated_tokens": 120,
        },
    )
    trace("tool_started", {"call_id": "call-7", "name": "query_abox"})
    trace(
        "tool_finished",
        {
            "call_id": "call-7",
            "name": "query_abox",
            "result": {"ok": True, "data": {"items": [{"id": 1}, {"id": 2}], "truncated": True}},
        },
    )
    trace(
        "tool_finished",
        {
            "call_id": "call-8",
            "name": "query_abox",
            "result": {"ok": True, "data": {"mode": "validate", "valid": True}},
        },
    )

    text = out.getvalue()
    assert "→ LLM: 2 messages (1 system hidden, ~120 tokens)" in text
    assert "▶ tool query_abox [call-7]" in text
    assert "◀ result query_abox [call-7] → 2 rows (truncated)" in text
    assert "◀ result query_abox [call-8] → static preflight" in text


def test_trace_printer_omits_redundant_llm_tool_call_event() -> None:
    out = io.StringIO()
    TracePrinter(stream=out)(
        "llm_tool_calls",
        {"calls": [{"name": "find_ontology_entities", "arguments": {"query": "album"}}]},
    )
    assert out.getvalue() == ""


def test_trace_printer_level_two_shows_tool_calls_and_payload_details() -> None:
    out = io.StringIO()
    trace = TracePrinter(stream=out, level=2)

    trace(
        "chat_request",
        {
            "message_count": 2,
            "visible_message_count": 1,
            "system_messages_omitted": 1,
            "estimated_tokens": 120,
            "messages": [{"role": "user", "content": "Which album sold most?"}],
        },
    )
    trace(
        "llm_tool_calls",
        {
            "calls": [
                {
                    "id": "call-1",
                    "name": "find_ontology_entities",
                    "arguments": {"query": "album sales"},
                }
            ]
        },
    )

    text = out.getvalue()
    assert "→ LLM: 2 messages (1 system hidden, ~120 tokens)" in text
    assert "tool calls: find_ontology_entities [call-1]" in text
    assert '"messages": [' in text
    assert '"content": "Which album sold most?"' in text
    assert '"arguments": {' in text


def test_trace_printer_reports_structured_tool_failures() -> None:
    out = io.StringIO()
    TracePrinter(stream=out)(
        "tool_finished",
        {
            "call_id": "call-8",
            "name": "find_ontology_entities",
            "result": {"ok": False, "error": {"code": "validation_error"}},
        },
    )
    assert "validation_error" in out.getvalue()
    assert "pending" in out.getvalue()


def test_trace_printer_reports_recovered_and_fatal_failures() -> None:
    out = io.StringIO()
    trace = TracePrinter(stream=out)

    trace(
        "trace_status",
        {
            "outcome": "answer",
            "tools": [
                {
                    "call_id": "call-8",
                    "name": "query_abox",
                    "status": "recovered",
                    "error_code": "unknown_concept",
                }
            ],
        },
    )
    trace(
        "trace_status",
        {
            "outcome": "chat_error",
            "tools": [
                {
                    "call_id": "call-9",
                    "name": "inspect_abox",
                    "status": "fatal",
                    "error_code": "validation_error",
                }
            ],
        },
    )

    text = out.getvalue()
    assert "recovered query_abox [call-8]" in text
    assert "fatal inspect_abox [call-9]" in text
