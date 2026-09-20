"""Non-public demo trace helper.

This script batch-runs the reference demo agent, records tool-call failures,
and writes one JSON object per question.  It supports both independent
questions and ordered multi-turn sessions; it does not judge answer quality.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import yaml
import sqlglot
from pydantic import ValidationError

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from oda.agent import ChatClient, ChatResult, ChatUsage, Conversation, DemoAgent  # noqa: E402
from oda.agent.tool_runner import is_cross_model_analytical_query  # noqa: E402
from oda.application.service import OdaService  # noqa: E402
from oda.errors import OdaError  # noqa: E402
from oda.query_diagnostics import ANALYTICAL_QUERY_RECOVERY_CLASSES  # noqa: E402
from oda.context.recall.factory import embedder_from_env  # noqa: E402
from oda.runtime.config import AgentConfig, load_config  # noqa: E402
from oda.transport.rest.contracts import TOOL_CONTRACTS  # noqa: E402
from oda.transport.tool_arguments import normalize_tool_arguments  # noqa: E402


EVALUATION_EXAMPLE = "Chinook"
EVALUATION_SLUG = "chinook"
DEFAULT_TBOX_PATH = "examples/chinook/tbox.yaml"
DEFAULT_QUESTIONS_PATH = "examples/chinook/demo_questions.yaml"
DEFAULT_REPORT_PATH = Path(__file__).resolve().with_name("eval-report.json")
QUESTION_REGIONS = ("objective", "analysis", "boundary")

PUBLIC_TOOL_NAMES = tuple(contract.name for contract in TOOL_CONTRACTS)

# These are trace-quality requirements, not an LLM answer-correctness judge.
# They make the high-value objective questions observable in a live report.
OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS: dict[str, dict[str, int | str]] = {
    "highest_sales_month": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
    "best_selling_track": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
    "employees_also_customers": {"required_outcome": "answer", "max_unrepaired_tool_calls": 0},
}


@dataclass(frozen=True)
class TraceQuestion:
    id: str
    question: str


RecordEnricher = Callable[[TraceQuestion, Sequence[tuple[str, dict]]], Mapping[str, Any] | None]


@dataclass(frozen=True)
class TraceSession:
    id: str
    questions: tuple[TraceQuestion, ...]


@dataclass(frozen=True)
class TimedTraceEvent:
    """One existing agent trace event annotated only for local evaluation."""

    kind: str
    payload: dict
    at: float


@dataclass(frozen=True)
class ChatCallMeasurement:
    """Safe timing and provider usage from one chat-completions request."""

    elapsed_ms: float
    usage: ChatUsage | None
    error_code: str | None = None


class TimedTraceCollector:
    """Capture existing trace events with a monotonic timestamp for this run."""

    def __init__(self) -> None:
        self.events: list[TimedTraceEvent] = []

    def __call__(self, kind: str, payload: dict) -> None:
        self.events.append(TimedTraceEvent(kind, payload, time.perf_counter()))

    def checkpoint(self) -> int:
        return len(self.events)


class MeasuredChatClient:
    """Evaluation-only wrapper; it does not alter prompts or chat behavior."""

    def __init__(self, delegate: ChatClient) -> None:
        self._delegate = delegate
        self.calls: list[ChatCallMeasurement] = []

    def complete(self, messages: list[dict], tools: Sequence[dict]) -> ChatResult:
        started = time.perf_counter()
        usage: ChatUsage | None = None
        error_code: str | None = None
        try:
            result = self._delegate.complete(messages, tools)
            usage = result.usage
            return result
        except OdaError as exc:
            error_code = exc.code
            raise
        finally:
            self.calls.append(
                ChatCallMeasurement(
                    elapsed_ms=(time.perf_counter() - started) * 1000,
                    usage=usage,
                    error_code=error_code,
                )
            )

    def checkpoint(self) -> int:
        return len(self.calls)


def load_trace_questions(path: str | Path, *, region: str | None = None) -> list[TraceQuestion]:
    """Load demo trace questions from a YAML file.

    A custom file uses ``{questions: [{id?: str, question: str}, ...]}``.
    The bundled file groups the same question-list shape under
    ``{regions: {<name>: {questions: [...]}}}``; pass ``region`` to select one.
    Missing ids are assigned as q1, q2, ... in file order.
    """
    source = Path(path)
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    if region is not None:
        regions = raw.get("regions") if isinstance(raw, dict) else None
        if not isinstance(regions, dict):
            raise ValueError("grouped demo trace YAML must contain a regions mapping")
        selected = regions.get(region)
        if not isinstance(selected, dict):
            raise ValueError(f"unknown demo question region: {region!r}")
        items = selected.get("questions")
    else:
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


def load_trace_sessions(
    path: str | Path, *, session_ids: Sequence[str] | None = None
) -> list[TraceSession]:
    """Load ordered, context-preserving question sessions from a YAML file."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    items = raw.get("sessions") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise ValueError("session demo trace YAML must contain a sessions list")
    requested = set(session_ids or [])
    sessions: list[TraceSession] = []
    known: set[str] = set()
    for index, item in enumerate(items, 1):
        if not isinstance(item, dict):
            raise ValueError(f"session #{index} must be a mapping")
        session_id = item.get("id")
        questions = item.get("questions")
        if not isinstance(session_id, str) or not session_id.strip():
            raise ValueError(f"session #{index} must have a non-empty id")
        if session_id in known:
            raise ValueError(f"duplicate session id: {session_id!r}")
        known.add(session_id)
        if not isinstance(questions, list) or not questions:
            raise ValueError(
                f"session {session_id!r} must contain a non-empty questions list"
            )
        parsed = tuple(_coerce_questions(questions))
        if not requested or session_id in requested:
            sessions.append(TraceSession(session_id, parsed))
    missing = requested - known
    if missing:
        raise ValueError(f"unknown demo session(s): {', '.join(sorted(missing))}")
    return sessions


def default_questions_path(suite: str = "objective") -> str:
    if suite not in QUESTION_REGIONS:
        raise ValueError(f"unknown demo question region: {suite!r}")
    return DEFAULT_QUESTIONS_PATH


def _coerce_questions(
    questions: Sequence[TraceQuestion | dict[str, Any]],
) -> list[TraceQuestion]:
    coerced: list[TraceQuestion] = []
    for index, question in enumerate(questions, 1):
        if isinstance(question, TraceQuestion):
            coerced.append(question)
            continue
        coerced.append(
            TraceQuestion(
                str(question.get("id") or f"q{index}"), str(question["question"])
            )
        )
    return coerced


def _request_identity(tool: str, arguments: dict) -> str | None:
    """Match requests conservatively; SQL equivalence and answer quality are not inferred."""
    try:
        normalized = normalize_tool_arguments(tool, arguments)
        if tool == "query_abox":
            normalized = {
                key: value for key, value in normalized.items()
                if key not in {"digest", "include_refs"}
            }
            statements = sqlglot.parse(normalized["sql"], read="postgres")
            if len(statements) != 1 or statements[0] is None:
                return None
            normalized["sql"] = statements[0].sql(dialect="postgres", pretty=False)
        return json.dumps(normalized, sort_keys=True, separators=(",", ":"))
    except (OdaError, ValidationError, sqlglot.errors.SqlglotError, ValueError, KeyError, TypeError):
        return None


def _failure_records(events: list[tuple[str, dict]]) -> list[dict]:
    started: dict[str, dict] = {}
    failures: list[dict] = []

    for kind, payload in events:
        if kind == "tool_started":
            started[payload["call_id"]] = {
                "tool": payload.get("name"),
                "arguments": payload.get("arguments") or {},
            }

    completed = [
        (
            index,
            payload.get("name"),
            (payload.get("result") or {}).get("ok"),
            payload.get("call_id"),
            started.get(payload.get("call_id"), {}).get("arguments") or {},
        )
        for index, (kind, payload) in enumerate(events)
        if kind == "tool_finished"
    ]

    for index, (kind, payload) in enumerate(events):
        if kind != "tool_finished":
            continue
        result = payload.get("result") or {}
        if result.get("ok") is not False:
            continue
        call_id = payload.get("call_id")
        error = result.get("error") or {}
        if error.get("code") == "repair_guard":
            continue
        start = started.get(call_id, {})
        tool = payload.get("name") or start.get("tool")
        failed_arguments = start.get("arguments") or {}
        identity = _request_identity(tool, failed_arguments)
        later_successes = [
            (completed_index, completed_id, completed_arguments)
            for completed_index, completed_tool, ok, completed_id, completed_arguments in completed
            if completed_index > index and completed_tool == tool and ok is True
        ]
        changed_execute = [
            (completed_index, completed_id)
            for completed_index, completed_id, completed_arguments in later_successes
            if tool == "query_abox"
            and completed_arguments.get("mode", "execute") == "execute"
            and _request_identity(tool, completed_arguments) not in {None, identity}
        ]
        recovery_index = changed_execute[0][0] if changed_execute else None
        has_public_recovery_plan = recovery_index is not None and all(
            any(
                completed_index > index
                and completed_index < recovery_index
                and completed_tool == required_tool
                and ok is True
                for completed_index, completed_tool, ok, _, _ in completed
            )
            for required_tool in ("find_entity_paths", "get_modeled_sql_recipe")
        )
        repair_class = (error.get("details") or {}).get("repair_class")
        needs_recipe_recovery = (
            tool == "query_abox"
            and repair_class in ANALYTICAL_QUERY_RECOVERY_CLASSES
            and is_cross_model_analytical_query(failed_arguments.get("sql"))
        )
        inspection_fallback = any(
            completed_index > index
            and completed_tool == "inspect_abox"
            and ok is True
            and completed_arguments.get("mode") in {"stats", "sample"}
            and completed_arguments.get("concept") == failed_arguments.get("concept")
            and completed_arguments.get("property") == failed_arguments.get("property")
            for completed_index, completed_tool, ok, _, completed_arguments in completed
        )
        same_request_execute = any(
            completed_arguments.get("mode", "execute") == "execute"
            and completed_id in started
            and _request_identity(tool, completed_arguments) == identity
            for _, completed_id, completed_arguments in later_successes
        )
        if needs_recipe_recovery:
            repaired = bool(changed_execute) and has_public_recovery_plan
        elif repair_class == "expression_property_values_unsupported":
            repaired = inspection_fallback
        elif repair_class in ANALYTICAL_QUERY_RECOVERY_CLASSES:
            repaired = bool(changed_execute)
        else:
            repaired = same_request_execute
        failures.append(
            {
                "call_id": call_id,
                "tool": tool,
                "arguments": failed_arguments,
                "error_code": error.get("code"),
                "message": error.get("message"),
                "hint": error.get("hint"),
                "repair_class": repair_class,
                "later_tool_success": bool(later_successes),
                "repaired": repaired,
            }
        )
    return failures


def _guard_records(events: list[tuple[str, dict]]) -> list[dict]:
    """Return controller interceptions separately from actual tool failures."""
    started: dict[str, dict] = {}
    guards: list[dict] = []
    for kind, payload in events:
        if kind == "tool_started":
            started[payload["call_id"]] = {
                "tool": payload.get("name"),
                "arguments": payload.get("arguments") or {},
            }
            continue
        if kind != "tool_finished":
            continue
        result = payload.get("result") or {}
        error = result.get("error") or {}
        if result.get("ok") is not False or error.get("code") != "repair_guard":
            continue
        call_id = payload.get("call_id")
        start = started.get(call_id, {})
        details = error.get("details") or {}
        guards.append(
            {
                "call_id": call_id,
                "tool": payload.get("name") or start.get("tool"),
                "arguments": start.get("arguments") or {},
                "repair_class": details.get("repair_class"),
                "blocked_repair_classes": details.get("blocked_repair_classes") or [],
            }
        )
    return guards


def _round_ms(value: float) -> float:
    return round(max(0.0, value), 2)


def _latency_summary(values: Sequence[float]) -> dict[str, float | int]:
    """Summarize positive-duration samples with nearest-rank percentiles."""
    if not values:
        return {"count": 0, "sum": 0.0, "p50": 0.0, "p95": 0.0, "max": 0.0}
    ordered = sorted(values)

    def percentile(fraction: float) -> float:
        return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)]

    return {
        "count": len(ordered),
        "sum": _round_ms(sum(ordered)),
        "p50": _round_ms(percentile(0.50)),
        "p95": _round_ms(percentile(0.95)),
        "max": _round_ms(ordered[-1]),
    }


def _tool_measurements(events: Sequence[TimedTraceEvent]) -> list[dict]:
    """Pair the existing public tool lifecycle events without retaining results."""
    started: dict[str, TimedTraceEvent] = {}
    measurements: list[dict] = []
    for event in events:
        call_id = event.payload.get("call_id")
        if not isinstance(call_id, str):
            continue
        if event.kind == "tool_started":
            started[call_id] = event
            continue
        if event.kind != "tool_finished":
            continue
        begin = started.pop(call_id, None)
        if begin is None:
            continue
        result = event.payload.get("result") or {}
        measurements.append(
            {
                "call_id": call_id,
                "tool": event.payload.get("name") or begin.payload.get("name"),
                "elapsed_ms": _round_ms((event.at - begin.at) * 1000),
                "ok": result.get("ok") is True,
            }
        )
    return measurements


def _usage_totals(calls: Sequence[ChatCallMeasurement]) -> dict[str, int]:
    fields = (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "cached_prompt_tokens",
        "reasoning_tokens",
    )
    totals = {field: 0 for field in fields}
    for call in calls:
        if call.usage is None:
            continue
        for field in fields:
            value = getattr(call.usage, field)
            if value is not None:
                totals[field] += value
    return totals


def _performance_record(
    *,
    wall_ms: float,
    chat_calls: Sequence[ChatCallMeasurement],
    timed_events: Sequence[TimedTraceEvent],
) -> dict:
    tool_calls = _tool_measurements(timed_events)
    by_tool: dict[str, list[float]] = {}
    for call in tool_calls:
        name = str(call.get("tool") or "unknown")
        by_tool.setdefault(name, []).append(float(call["elapsed_ms"]))
    return {
        "wall_ms": _round_ms(wall_ms),
        "llm": {
            "requests": len(chat_calls),
            "reported_usage_calls": sum(call.usage is not None for call in chat_calls),
            "usage_unavailable_calls": sum(call.usage is None for call in chat_calls),
            "token_usage": _usage_totals(chat_calls),
            "latency_ms": _latency_summary([call.elapsed_ms for call in chat_calls]),
            "calls": [
                {
                    "elapsed_ms": _round_ms(call.elapsed_ms),
                    "usage": call.usage.to_dict() if call.usage is not None else None,
                    "error_code": call.error_code,
                }
                for call in chat_calls
            ],
        },
        "tools": {
            "calls": len(tool_calls),
            "sum_elapsed_ms": _round_ms(sum(float(call["elapsed_ms"]) for call in tool_calls)),
            "by_tool": [
                {"tool": name, "latency_ms": _latency_summary(values)}
                for name, values in sorted(by_tool.items())
            ],
            "call_details": tool_calls,
        },
    }


def _record(
    question: TraceQuestion,
    answer: str,
    outcome: str,
    attempts: list[dict],
    events: list[tuple[str, dict]],
    *,
    wall_ms: float | None = None,
    chat_calls: Sequence[ChatCallMeasurement] = (),
    timed_events: Sequence[TimedTraceEvent] = (),
    record_enricher: RecordEnricher | None = None,
) -> dict:
    failures = _failure_records(events)
    guards = _guard_records(events)
    record = {
        "id": question.id,
        "question": question.question,
        "outcome": outcome,
        "answer": answer,
        "tool_calls": sum(1 for kind, _ in events if kind == "tool_started"),
        "failed_tool_calls": len(failures),
        "repaired_tool_calls": sum(1 for failure in failures if failure.get("repaired")),
        "guarded_tool_calls": len(guards),
        "failures": failures,
        "guarded_calls": guards,
        "attempts": attempts,
    }
    if wall_ms is not None:
        record["performance"] = _performance_record(
            wall_ms=wall_ms,
            chat_calls=chat_calls,
            timed_events=timed_events,
        )
    if record_enricher is not None:
        enrichment = record_enricher(question, events)
        if enrichment is not None:
            record.update(enrichment)
    return record


def run_demo_trace(
    questions: Sequence[TraceQuestion | dict[str, Any]],
    service: OdaService,
    chat: ChatClient,
    *,
    max_turns: int | None = None,
    agent_config: AgentConfig | None = None,
    progress: Callable[[str], None] | None = None,
    record_enricher: RecordEnricher | None = None,
) -> list[dict]:
    """Run each question through a fresh DemoAgent and collect objective trace data."""
    records: list[dict] = []
    measured_chat = MeasuredChatClient(chat)
    items = _coerce_questions(questions)
    total = len(items)
    for index, question in enumerate(items, 1):
        if progress is not None:
            progress(f"→ [{index}/{total}] {question.id}: {question.question}")
        collector = TimedTraceCollector()
        chat_start = measured_chat.checkpoint()
        started = time.perf_counter()
        agent = DemoAgent(
            service,
            measured_chat,
            max_turns=max_turns,
            agent_config=agent_config,
            trace=collector,
        )
        answer = agent.run(question.question)
        record = _record(
            question,
            answer,
            agent.last_outcome,
            agent.last_attempts,
            [(event.kind, event.payload) for event in collector.events],
            wall_ms=(time.perf_counter() - started) * 1000,
            chat_calls=measured_chat.calls[chat_start:],
            timed_events=collector.events,
            record_enricher=record_enricher,
        )
        records.append(record)
        if progress is not None:
            progress(
                f"  ✓ {question.id}: outcome={record['outcome']} "
                f"tool_calls={record['tool_calls']} failed={record['failed_tool_calls']}"
            )
            for failure in record["failures"]:
                progress(
                    f"    ! {failure.get('tool')} {failure.get('error_code')} "
                    f"(repaired={'yes' if failure.get('repaired') else 'no'})"
                )
    return records


def run_demo_trace_sessions(
    sessions: Sequence[TraceSession | dict[str, Any]],
    service: OdaService,
    chat: ChatClient,
    *,
    max_turns: int | None = None,
    agent_config: AgentConfig | None = None,
    progress: Callable[[str], None] | None = None,
    record_enricher: RecordEnricher | None = None,
) -> list[dict]:
    """Run each session with one Agent; isolate conversation state between sessions."""
    normalized: list[TraceSession] = []
    for index, session in enumerate(sessions, 1):
        if isinstance(session, TraceSession):
            normalized.append(session)
            continue
        session_id = str(session.get("id") or f"session_{index}")
        normalized.append(
            TraceSession(session_id, tuple(_coerce_questions(session["questions"])))
        )

    records: list[dict] = []
    measured_chat = MeasuredChatClient(chat)
    for session_index, session in enumerate(normalized, 1):
        if progress is not None:
            progress(
                f"→ session [{session_index}/{len(normalized)}] {session.id}: "
                f"{len(session.questions)} question(s)"
            )
        collector = TimedTraceCollector()
        conversation = Conversation(
            service,
            measured_chat,
            max_turns=max_turns,
            agent_config=agent_config,
            trace=collector,
        )
        for question_index, question in enumerate(session.questions, 1):
            if progress is not None:
                progress(
                    f"  → [{question_index}/{len(session.questions)}] "
                    f"{question.id}: {question.question}"
                )
            event_start = collector.checkpoint()
            chat_start = measured_chat.checkpoint()
            started = time.perf_counter()
            answer = conversation.ask(question.question)
            question_events = collector.events[event_start:]
            record = _record(
                question,
                answer,
                conversation.last_outcome,
                conversation.last_attempts,
                [(event.kind, event.payload) for event in question_events],
                wall_ms=(time.perf_counter() - started) * 1000,
                chat_calls=measured_chat.calls[chat_start:],
                timed_events=question_events,
                record_enricher=record_enricher,
            )
            record["session_id"] = session.id
            record["session_question_index"] = question_index
            records.append(record)
            if progress is not None:
                progress(
                    f"    ✓ {question.id}: outcome={record['outcome']} "
                    f"tool_calls={record['tool_calls']} failed={record['failed_tool_calls']}"
                )
                for failure in record["failures"]:
                    progress(
                        f"      ! {failure.get('tool')} {failure.get('error_code')} "
                        f"(repaired={'yes' if failure.get('repaired') else 'no'})"
                    )
    return records


def write_json_report(path: str | Path, report: dict) -> None:
    """Write the complete example evaluation report as readable JSON."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(report, ensure_ascii=False, default=str, indent=2) + "\n",
        encoding="utf-8",
    )


def _performance_summary(records: Sequence[dict]) -> dict:
    """Aggregate only measured report fields; absent legacy records stay zeroed."""
    question_walls: list[float] = []
    llm_calls: list[dict] = []
    tool_calls: list[dict] = []
    for record in records:
        performance = record.get("performance")
        if not isinstance(performance, dict):
            continue
        wall = performance.get("wall_ms")
        if isinstance(wall, (int, float)) and not isinstance(wall, bool):
            question_walls.append(float(wall))
        llm = performance.get("llm")
        if isinstance(llm, dict):
            llm_calls.extend(call for call in llm.get("calls") or [] if isinstance(call, dict))
        tools = performance.get("tools")
        if isinstance(tools, dict):
            tool_calls.extend(call for call in tools.get("call_details") or [] if isinstance(call, dict))

    token_fields = (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "cached_prompt_tokens",
        "reasoning_tokens",
    )
    token_usage = {field: 0 for field in token_fields}
    reported_usage_calls = 0
    for call in llm_calls:
        usage = call.get("usage")
        if not isinstance(usage, dict):
            continue
        reported_usage_calls += 1
        for field in token_fields:
            value = usage.get(field)
            if isinstance(value, int) and not isinstance(value, bool):
                token_usage[field] += value

    by_tool: dict[str, list[float]] = {}
    for call in tool_calls:
        elapsed = call.get("elapsed_ms")
        if not isinstance(elapsed, (int, float)) or isinstance(elapsed, bool):
            continue
        by_tool.setdefault(str(call.get("tool") or "unknown"), []).append(float(elapsed))
    return {
        "question_wall_ms": _latency_summary(question_walls),
        "llm": {
            "requests": len(llm_calls),
            "reported_usage_calls": reported_usage_calls,
            "usage_unavailable_calls": len(llm_calls) - reported_usage_calls,
            "token_usage": token_usage,
            "latency_ms": _latency_summary(
                [float(call["elapsed_ms"]) for call in llm_calls if isinstance(call.get("elapsed_ms"), (int, float))]
            ),
        },
        "tools": {
            "calls": len(tool_calls),
            "sum_elapsed_ms": _round_ms(
                sum(float(call["elapsed_ms"]) for call in tool_calls if isinstance(call.get("elapsed_ms"), (int, float)))
            ),
            "by_tool": [
                {"tool": name, "latency_ms": _latency_summary(values)}
                for name, values in sorted(by_tool.items())
            ],
        },
    }


def summarize_records(records: Sequence[dict]) -> dict:
    """Return aggregate counts for terminal display."""
    modes: dict[tuple[str, str], int] = {}
    repair_classes: dict[str, dict[str, int | str]] = {}
    unrepaired_question_ids: list[str] = []
    guarded_question_ids: list[str] = []
    wound_down_question_ids: list[str] = []
    turn_budget_question_ids: list[str] = []
    question_failure_modes: list[dict[str, Any]] = []
    terminal_quality_risk_ids: list[str] = []
    tool_counts: dict[str, dict[str, int | str]] = {
        name: {"tool": name, "calls": 0, "failures": 0, "repairs": 0}
        for name in PUBLIC_TOOL_NAMES
    }
    for record in records:
        question_id = str(record.get("id"))
        failures = record.get("failures") or []
        guards = record.get("guarded_calls") or []
        unrepaired = [failure for failure in failures if not failure.get("repaired")]
        if unrepaired:
            unrepaired_question_ids.append(question_id)
        if guards:
            guarded_question_ids.append(question_id)
        if record.get("outcome") == "wound_down":
            wound_down_question_ids.append(question_id)
        if record.get("outcome") == "answer_after_turn_budget":
            turn_budget_question_ids.append(question_id)
        failure_modes: list[dict[str, str]] = []
        seen_failure_modes: set[tuple[str, str]] = set()
        for failure in failures:
            mode = (str(failure.get("tool")), str(failure.get("error_code")))
            if mode not in seen_failure_modes:
                seen_failure_modes.add(mode)
                failure_modes.append({"tool": mode[0], "error_code": mode[1]})
        if failure_modes:
            question_failure_modes.append({"id": question_id, "failure_modes": failure_modes})

        requirement = OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS.get(question_id)
        if requirement is not None and (
            record.get("outcome") != requirement["required_outcome"]
            or len(unrepaired) > requirement["max_unrepaired_tool_calls"]
        ):
            terminal_quality_risk_ids.append(question_id)
        for attempt in record.get("attempts") or []:
            name = str(attempt.get("tool"))
            if name not in tool_counts:
                tool_counts[name] = {"tool": name, "calls": 0, "failures": 0, "repairs": 0}
            tool_counts[name]["calls"] = int(tool_counts[name]["calls"]) + 1
        for failure in record.get("failures") or []:
            tool = str(failure.get("tool"))
            if tool not in tool_counts:
                tool_counts[tool] = {"tool": tool, "calls": 0, "failures": 0, "repairs": 0}
            tool_counts[tool]["failures"] = int(tool_counts[tool]["failures"]) + 1
            if failure.get("repaired"):
                tool_counts[tool]["repairs"] = int(tool_counts[tool]["repairs"]) + 1
            key = (tool, str(failure.get("error_code")))
            modes[key] = modes.get(key, 0) + 1
            repair_class = failure.get("repair_class")
            if isinstance(repair_class, str) and repair_class:
                entry = repair_classes.setdefault(
                    repair_class,
                    {"repair_class": repair_class, "failures": 0, "repairs": 0},
                )
                entry["failures"] = int(entry["failures"]) + 1
                if failure.get("repaired"):
                    entry["repairs"] = int(entry["repairs"]) + 1
    tools = [tool_counts[name] for name in PUBLIC_TOOL_NAMES]
    tools.extend(tool_counts[name] for name in sorted(set(tool_counts) - set(PUBLIC_TOOL_NAMES)))
    return {
        "questions": len(records),
        "tool_calls": sum(int(item["calls"]) for item in tools),
        "failed_tool_calls": sum(int(item["failures"]) for item in tools),
        "repaired_tool_calls": sum(int(item["repairs"]) for item in tools),
        "guarded_tool_calls": sum(len(record.get("guarded_calls") or []) for record in records),
        "unrepaired_question_ids": unrepaired_question_ids,
        "guarded_question_ids": guarded_question_ids,
        "wound_down_question_ids": wound_down_question_ids,
        "answer_after_turn_budget_question_ids": turn_budget_question_ids,
        "question_failure_modes": question_failure_modes,
        "terminal_quality_requirements": [
            {"id": question_id, **requirement}
            for question_id, requirement in OBJECTIVE_TERMINAL_QUALITY_REQUIREMENTS.items()
        ],
        "terminal_quality_risk_ids": terminal_quality_risk_ids,
        "tools": tools,
        "top_failure_modes": [
            {"tool": tool, "error_code": error_code, "count": count}
            for (tool, error_code), count in sorted(
                modes.items(), key=lambda item: (-item[1], item[0][0], item[0][1])
            )
        ],
        "repair_classes": [repair_classes[name] for name in sorted(repair_classes)],
        "performance": _performance_summary(records),
    }


def build_report(
    records: Sequence[dict],
    *,
    suite: str,
    questions_path: str,
    tbox: str,
    sessions: Sequence[TraceSession] | None = None,
    run_wall_ms: float | None = None,
) -> dict:
    """Build the self-contained, non-sensitive evaluation report."""
    report = {
        "format_version": 2,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "suite": suite,
        "questions_path": questions_path,
        "tbox": tbox,
        "summary": summarize_records(records),
        "records": list(records),
    }
    if run_wall_ms is not None:
        report["run"] = {"wall_ms": _round_ms(run_wall_ms)}
    if sessions is not None:
        report["sessions"] = [
            {
                "id": session.id,
                "questions": len(session.questions),
                "summary": summarize_records(
                    [record for record in records if record.get("session_id") == session.id]
                ),
            }
            for session in sessions
        ]
    return report


def _resolve_abox(args: argparse.Namespace, config) -> str:
    dsn = args.abox or args.dsn or config.effective_abox or os.environ.get("ODA_ABOX") or os.environ.get("ODA_DSN")
    if not dsn:
        raise ValueError("--abox is required (or set ODA_ABOX / config abox)")
    return dsn


def _resolve_tbox(args: argparse.Namespace, config) -> str:
    return args.tbox or config.tbox or os.environ.get("ODA_TBOX") or DEFAULT_TBOX_PATH


def _chat_settings(args: argparse.Namespace, config):
    chat_base = args.chat_base_url or os.environ.get("ODA_CHAT_BASE_URL") or config.chat.base_url
    chat_model = args.chat_model or os.environ.get("ODA_CHAT_MODEL") or config.chat.model
    chat_key = args.chat_api_key or os.environ.get("ODA_CHAT_API_KEY") or config.chat.api_key
    chat_timeout = args.chat_timeout or float(os.environ.get("ODA_CHAT_TIMEOUT") or config.agent.chat_timeout)
    max_turns = args.max_turns or int(os.environ.get("ODA_MAX_TURNS") or config.agent.max_turns)
    if not chat_base:
        raise ValueError("ODA_CHAT_BASE_URL (or config chat.base_url) is not set")
    if not chat_model:
        raise ValueError("ODA_CHAT_MODEL (or config chat.model) is not set")
    if not chat_key:
        raise ValueError("ODA_CHAT_API_KEY (or config chat.api_key) is not set")
    return chat_base, chat_key, chat_model, chat_timeout, max_turns


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"examples/{EVALUATION_SLUG}/eval-demo.sh",
        description=(
            "Run demo questions and write a JSON tool-failure report. "
            "This example helper records tool failures only; it does not judge answer correctness."
        ),
    )
    parser.add_argument(
        "--suite",
        choices=QUESTION_REGIONS,
        default="objective",
        help=f"named region in the bundled {EVALUATION_EXAMPLE} questions file (default: objective)",
    )
    parser.add_argument(
        "--questions",
        default=None,
        help="questions YAML; use --sessions for ordered conversation sessions",
    )
    parser.add_argument(
        "--sessions",
        action="store_true",
        help="read ordered conversation sessions from --questions instead of independent questions",
    )
    parser.add_argument(
        "--session",
        action="append",
        default=[],
        help="run only one named session; repeat to select multiple sessions (requires --sessions)",
    )
    parser.add_argument(
        "--json",
        default=str(DEFAULT_REPORT_PATH),
        help="output JSON report path (default: eval-report.json next to this script)",
    )
    parser.add_argument("--config", default=None, help="path to oda.config.yaml (env ODA_CONFIG)")
    parser.add_argument(
        "--tbox",
        default=None,
        help=f"path to T-Box YAML (default: {DEFAULT_TBOX_PATH})",
    )
    parser.add_argument("--abox", default=None, help="A-Box PostgreSQL DSN (env ODA_ABOX)")
    parser.add_argument("--dsn", default=None, help="deprecated alias for --abox (env ODA_DSN)")
    parser.add_argument(
        "--allow-write-actions",
        action="store_true",
        default=os.environ.get("ODA_ALLOW_WRITE_ACTIONS") == "1",
        help="permit write actions without approval (dangerous; default: off)",
    )
    parser.add_argument("--embedding-model", default=None, help="embedding model name (env ODA_EMBEDDING_MODEL)")
    parser.add_argument(
        "--embedding-base-url",
        default=None,
        help="OpenAI-compatible embeddings base URL (env ODA_EMBEDDING_BASE_URL)",
    )
    parser.add_argument("--embedding-api-key", default=None, help="embeddings API key (env ODA_EMBEDDING_API_KEY)")
    parser.add_argument("--chat-model", default=None, help="chat model (env ODA_CHAT_MODEL)")
    parser.add_argument("--chat-base-url", default=None, help="chat base URL (env ODA_CHAT_BASE_URL)")
    parser.add_argument("--chat-api-key", default=None, help="chat API key (env ODA_CHAT_API_KEY)")
    parser.add_argument("--chat-timeout", type=float, default=None, help="chat read timeout seconds")
    parser.add_argument("--max-turns", type=int, default=None, help="tool-loop turns per question")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    try:
        from dotenv import load_dotenv

        load_dotenv()
        args = build_parser().parse_args(argv)
        config = load_config(args.config)
        dsn = _resolve_abox(args, config)
        tbox = _resolve_tbox(args, config)
        chat_base, chat_key, chat_model, chat_timeout, max_turns = _chat_settings(args, config)
        embedder = embedder_from_env(
            model=args.embedding_model,
            base_url=args.embedding_base_url,
            api_key=args.embedding_api_key,
            config=config,
        )
        service = OdaService.from_config(
            tbox,
            dsn,
            allow_write_actions=args.allow_write_actions,
            embedder=embedder,
            statement_timeout_ms=config.engine.statement_timeout_ms,
        )
        if args.sessions and not args.questions:
            raise ValueError("--sessions requires --questions <sessions.yaml>")
        if args.session and not args.sessions:
            raise ValueError("--session requires --sessions")
        questions_path = args.questions or default_questions_path(args.suite)
        sessions = load_trace_sessions(questions_path, session_ids=args.session) if args.sessions else None
        questions = None if sessions is not None else load_trace_questions(
            questions_path, region=None if args.questions else args.suite,
        )
        print("Demo trace run")
        print("mode: sessions" if sessions is not None else f"suite: {args.suite}" + (" (custom questions override)" if args.questions else ""))
        print(f"questions: {questions_path} ({sum(len(item.questions) for item in sessions) if sessions is not None else len(questions)} items)")
        print(f"tbox: {tbox}")
        print(f"json: {args.json}")
        print(f"chat model: {chat_model}")
        print("")
        chat = ChatClient(chat_base, chat_key, chat_model, timeout=chat_timeout)
        run_started = time.perf_counter()
        records = run_demo_trace_sessions(
            sessions, service, chat, max_turns=max_turns, agent_config=config.agent, progress=print,
        ) if sessions is not None else run_demo_trace(
            questions or [], service, chat, max_turns=max_turns, agent_config=config.agent, progress=print,
        )
        run_wall_ms = (time.perf_counter() - run_started) * 1000
        report = build_report(
            records,
            suite="sessions" if sessions is not None else args.suite,
            questions_path=questions_path,
            tbox=tbox,
            sessions=sessions,
            run_wall_ms=run_wall_ms,
        )
        write_json_report(args.json, report)
    except ValueError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 1

    summary = summarize_records(records)
    print(f"✓ wrote {summary['questions']} evaluation record(s) to {args.json}")
    print(
        f"tool calls: {summary['tool_calls']}  "
        f"failed: {summary['failed_tool_calls']}  "
        f"repaired: {summary['repaired_tool_calls']}"
    )
    performance = summary["performance"]
    llm = performance["llm"]
    print(
        f"timing: wall={report.get('run', {}).get('wall_ms', 0):.2f}ms  "
        f"llm p50/p95={llm['latency_ms']['p50']:.2f}/{llm['latency_ms']['p95']:.2f}ms"
    )
    print(
        f"tokens (provider-reported {llm['reported_usage_calls']}/{llm['requests']} calls): "
        f"prompt={llm['token_usage']['prompt_tokens']}  "
        f"completion={llm['token_usage']['completion_tokens']}  "
        f"total={llm['token_usage']['total_tokens']}"
    )
    print("tools:")
    for item in summary["tools"]:
        print(
            f"  - {item['tool']}: calls={item['calls']} "
            f"failed={item['failures']} repaired={item['repairs']}"
        )
    if summary["top_failure_modes"]:
        print("top failures:")
        for item in summary["top_failure_modes"][:10]:
            print(f"  - {item['tool']} {item['error_code']}: {item['count']}")
    else:
        print("top failures: none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
