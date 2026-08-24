"""Batch trace collection for the reference demo agent."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

from ..application.service import OdaService
from ..runtime.config import AgentConfig
from .chat import ChatClient
from .conversation import DemoAgent


@dataclass(frozen=True)
class TraceQuestion:
    id: str
    question: str


def load_trace_questions(path: str | Path) -> list[TraceQuestion]:
    """Load demo trace questions from a YAML file.

    Expected shape:
    ``{questions: [{id?: str, question: str}, ...]}``. Missing ids are assigned
    as q1, q2, ... in file order.
    """
    source = Path(path)
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    items = raw.get("questions") if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise ValueError("demo trace YAML must contain a questions list")
    questions: list[TraceQuestion] = []
    for index, item in enumerate(items, 1):
        if isinstance(item, str):
            question_id, question = f"q{index}", item
        elif isinstance(item, dict):
            question = item.get("question")
            question_id = item.get("id") or f"q{index}"
        else:
            raise ValueError(f"question #{index} must be a string or mapping")
        if not isinstance(question, str) or not question.strip():
            raise ValueError(f"question #{index} must have a non-empty question")
        questions.append(TraceQuestion(str(question_id), question.strip()))
    return questions


def _coerce_questions(questions: Sequence[TraceQuestion | dict[str, Any]]) -> list[TraceQuestion]:
    coerced: list[TraceQuestion] = []
    for index, question in enumerate(questions, 1):
        if isinstance(question, TraceQuestion):
            coerced.append(question)
            continue
        coerced.append(TraceQuestion(str(question.get("id") or f"q{index}"), str(question["question"])))
    return coerced


def _failure_records(events: list[tuple[str, dict]]) -> list[dict]:
    started: dict[str, dict] = {}
    statuses: dict[str, dict] = {}
    failures: list[dict] = []

    for kind, payload in events:
        if kind == "tool_started":
            started[payload["call_id"]] = {
                "tool": payload.get("name"),
                "arguments": payload.get("arguments") or {},
            }
        elif kind == "trace_status":
            for tool in payload.get("tools") or []:
                statuses[tool.get("call_id")] = tool

    for kind, payload in events:
        if kind != "tool_finished":
            continue
        result = payload.get("result") or {}
        if result.get("ok") is not False:
            continue
        call_id = payload.get("call_id")
        error = result.get("error") or {}
        status = statuses.get(call_id, {}).get("status") or payload.get("failure_status") or "pending"
        start = started.get(call_id, {})
        failures.append(
            {
                "call_id": call_id,
                "tool": payload.get("name") or start.get("tool"),
                "arguments": start.get("arguments") or {},
                "error_code": error.get("code"),
                "message": error.get("message"),
                "hint": error.get("hint"),
                "status": status,
            }
        )
    return failures


def _record(
    question: TraceQuestion,
    answer: str,
    outcome: str,
    attempts: list[dict],
    events: list[tuple[str, dict]],
) -> dict:
    failures = _failure_records(events)
    return {
        "id": question.id,
        "question": question.question,
        "outcome": outcome,
        "answer": answer,
        "tool_calls": sum(1 for kind, _ in events if kind == "tool_started"),
        "failed_tool_calls": len(failures),
        "recovered_tool_calls": sum(1 for failure in failures if failure.get("status") == "recovered"),
        "fatal_tool_calls": sum(1 for failure in failures if failure.get("status") == "fatal"),
        "failures": failures,
        "attempts": attempts,
    }


def run_demo_trace(
    questions: Sequence[TraceQuestion | dict[str, Any]],
    service: OdaService,
    chat: ChatClient,
    *,
    max_turns: int | None = None,
    agent_config: AgentConfig | None = None,
) -> list[dict]:
    """Run each question through a fresh DemoAgent and collect objective trace data."""
    records: list[dict] = []
    for question in _coerce_questions(questions):
        events: list[tuple[str, dict]] = []
        agent = DemoAgent(
            service,
            chat,
            max_turns=max_turns,
            agent_config=agent_config,
            trace=lambda kind, payload: events.append((kind, payload)),
        )
        answer = agent.run(question.question)
        records.append(_record(question, answer, agent.last_outcome, agent.last_attempts, events))
    return records


def write_jsonl(path: str | Path, records: Iterable[dict]) -> None:
    """Write one JSON object per line."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")


def summarize_records(records: Sequence[dict]) -> dict:
    """Return aggregate counts for terminal display."""
    modes: dict[tuple[str, str], int] = {}
    for record in records:
        for failure in record.get("failures") or []:
            key = (str(failure.get("tool")), str(failure.get("error_code")))
            modes[key] = modes.get(key, 0) + 1
    return {
        "questions": len(records),
        "tool_calls": sum(int(record.get("tool_calls") or 0) for record in records),
        "failed_tool_calls": sum(int(record.get("failed_tool_calls") or 0) for record in records),
        "recovered_tool_calls": sum(int(record.get("recovered_tool_calls") or 0) for record in records),
        "fatal_tool_calls": sum(int(record.get("fatal_tool_calls") or 0) for record in records),
        "top_failure_modes": [
            {"tool": tool, "error_code": error_code, "count": count}
            for (tool, error_code), count in sorted(
                modes.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
            )
        ],
    }
