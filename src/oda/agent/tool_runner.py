"""Tool execution loop for the reference Oda agent."""

from __future__ import annotations

import concurrent.futures
import json
import logging
from typing import Any, Callable, Optional

from pydantic import ValidationError

from ..application.service import OdaService
from ..errors import OdaError, repair_hint
from ..runtime.config import DEFAULT_CONFIG
from ..transport.tool_arguments import normalize_tool_arguments
from .chat import ChatClient
from .prompts import TOOL_SPECS, WIND_DOWN_PROMPT

logger = logging.getLogger(__name__)


def _public_service_event(kind: str, payload: dict) -> dict | None:
    """Return the small, explicitly safe service-event DTO for agent traces.

    Service listeners are trusted diagnostics and can include generated physical
    SQL or result samples.  Agent and Web traces are a public transport: they
    receive only the fields named here, never a copy of a listener payload.
    """
    if kind == "query_abox":
        return {
            "kind": kind,
            "payload": {
                "sql": payload.get("modeled_sql"),
                "rows": payload.get("rows", 0),
                "truncated": bool(payload.get("truncated", False)),
            },
        }
    if kind == "find_ontology_entities":
        return {
            "kind": kind,
            "payload": {
                "query": payload.get("query"),
                "exact": payload.get("exact", 0),
                "cards": len(payload.get("cards") or []),
            },
        }
    if kind == "find_entity_paths":
        return {
            "kind": kind,
            "payload": {
                "a": payload.get("a"),
                "b": payload.get("b"),
                "paths": payload.get("paths", 0),
            },
        }
    if kind == "get_ontology_entity":
        return {"kind": kind, "payload": {"concept": payload.get("concept")}}
    if kind == "inspect_abox":
        return {
            "kind": kind,
            "payload": {
                "mode": payload.get("mode"),
                "concept": payload.get("concept"),
                "property": payload.get("property"),
                "rows": payload.get("rows"),
                "values_count": payload.get("values_count"),
            },
        }
    if kind == "invoke_action":
        result = payload.get("result") or {}
        return {
            "kind": kind,
            "payload": {
                "concept": payload.get("concept"),
                "action": payload.get("action"),
                "rows": result.get("rows"),
                "rowcount": result.get("rowcount"),
            },
        }
    return None


def _run_tool(service: OdaService, name: str, arguments: dict) -> dict:
    """Execute one tool; failures are returned as data, never raised."""
    try:
        arguments = normalize_tool_arguments(name, arguments)
        if name == "find_ontology_entities":
            data = service.recall(**arguments)
        elif name == "get_ontology_entity":
            data = service.expand(arguments["concept"], arguments.get("kind"))
        elif name == "query_abox":
            data = service.query(
                arguments["sql"],
                arguments.get("parameters", {}),
                digest=arguments.get("digest", True),
                include_refs=arguments.get("include_refs", False),
            )
        elif name == "invoke_action":
            data = service.invoke_action(
                arguments["concept"],
                arguments["action"],
                arguments["key"],
                arguments.get("args"),
                arguments.get("idempotency_key"),
                arguments.get("approval_id"),
                dry_run=arguments.get("dry_run", False),
            )
        elif name == "find_entity_paths":
            data = service.relate(
                arguments["concept_a"],
                arguments["concept_b"],
                arguments.get("kind_a"),
                arguments.get("kind_b"),
            )
        elif name == "find_properties":
            data = service.find_properties(arguments["property"])
        elif name == "list_ontology_entities":
            data = service.list_ontology_entities(arguments.get("domain"), arguments.get("kind"))
            if arguments.get("include_domains"):
                data = {**data, **service.domains()}
        elif name == "inspect_abox":
            mode = arguments["mode"]
            if mode == "sample":
                data = service.sample(arguments["concept"], arguments.get("limit", 5))
            elif mode == "stats":
                data = service.profile_property_stats(arguments["concept"], arguments.get("property"))
            elif mode == "values":
                data = service.profile_property_values(
                    arguments["concept"],
                    arguments.get("property"),
                    arguments.get("limit", 50),
                )
            else:
                return {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "message": "inspect_abox mode must be one of sample, stats, values",
                        "hint": repair_hint(name, "validation_error", "mode must be one of sample, stats, values"),
                    },
                }
        else:
            hint = repair_hint(name, "unknown_concept", f"unknown tool {name!r}")
            return {
                "ok": False,
                "error": {
                    "code": "unknown_concept",
                    "message": f"unknown tool {name!r}",
                    "hint": hint,
                },
            }
        return {"ok": True, "data": data}
    except OdaError as exc:
        hint = exc.hint or repair_hint(name, exc.code, exc.message)
        error = {"code": exc.code, "message": exc.message, "hint": hint}
        if exc.details:
            error["details"] = exc.details
        return {
            "ok": False,
            "error": error,
        }
    except KeyError as exc:
        field = str(exc.args[0]) if exc.args else "unknown"
        message = f"missing required argument {field!r}"
        return {
            "ok": False,
            "error": {
                "code": "validation_error",
                "message": message,
                "hint": repair_hint(name, "validation_error", message),
            },
        }
    except ValidationError as exc:
        details = [
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        ]
        hint = _validation_hint(name, details)
        error = {"code": "validation_error", "message": "; ".join(details)}
        if hint:
            error["hint"] = hint
        return {
            "ok": False,
            "error": error,
        }
    except Exception as exc:  # noqa: BLE001 - the model should see failures as data
        logger.exception("tool %s failed", name)
        return {
            "ok": False,
            "error": {"code": "internal_error", "message": str(exc)[:200]},
        }


def _validation_hint(name: str, details: list[str]) -> Optional[str]:
    return repair_hint(name, "validation_error", "; ".join(details))


def _run_traced_tool(
    service: OdaService,
    call_id: str,
    name: str,
    arguments: dict,
    trace: Optional[Callable[[str, dict], None]],
) -> dict:
    """Run one tool with a correlated, invocation-scoped trace lifecycle."""
    if trace is not None:
        trace(
            "tool_started",
            {"call_id": call_id, "name": name, "arguments": arguments},
        )

    service_events: list[dict] = []

    def collect(kind: str, payload: dict) -> None:
        event = _public_service_event(kind, payload)
        if event is not None:
            service_events.append(event)

    with service.trace_listener(collect):
        outcome = _run_tool(service, name, arguments)
    if trace is not None:
        payload = {
            "call_id": call_id,
            "name": name,
            "result": outcome,
            "service_events": service_events,
        }
        if not outcome.get("ok"):
            payload["failure_status"] = "pending"
        trace(
            "tool_finished",
            payload,
        )
    return outcome


def _trace_json_value(value: Any) -> Any:
    """Decode JSON strings for display without changing the LLM payload."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _trace_messages(messages: list[dict]) -> tuple[list[dict], int]:
    """Return a display-safe LLM history with system prompts removed."""
    visible: list[dict] = []
    system_messages_omitted = 0
    for message in messages:
        role = message.get("role")
        if role == "system":
            system_messages_omitted += 1
            continue
        rendered: dict[str, Any] = {"role": role}
        if "content" in message:
            content = message.get("content")
            rendered["content"] = (
                _trace_json_value(content) if role == "tool" else content
            )
        if message.get("tool_call_id") is not None:
            rendered["tool_call_id"] = message["tool_call_id"]
        if message.get("tool_calls"):
            calls: list[dict] = []
            for call in message["tool_calls"]:
                function = call.get("function") or {}
                calls.append(
                    {
                        "id": call.get("id"),
                        "type": call.get("type"),
                        "function": {
                            "name": function.get("name"),
                            "arguments": _trace_json_value(
                                function.get("arguments")
                            ),
                        },
                    }
                )
            rendered["tool_calls"] = calls
        visible.append(rendered)
    return visible, system_messages_omitted


def _complete_turn(
    service: OdaService,
    chat: ChatClient,
    messages: list[dict],
    max_turns: int,
    trace: Optional[Callable[[str, dict], None]] = None,
    outcome: Optional[dict] = None,
    attempts: Optional[list] = None,
    max_parallel_tools: Optional[int] = None,
) -> str:
    """Run the tool loop over *messages* until the model answers directly."""
    if max_parallel_tools is None:
        max_parallel_tools = DEFAULT_CONFIG.agent.max_parallel_tools
    failed_tools: list[dict[str, Any]] = []

    def finish_with_outcome(kind: str) -> None:
        if trace is None or not failed_tools:
            return
        status = "recovered" if kind in {"answer", "clarify", "wound_down"} else "fatal"
        trace(
            "trace_status",
            {
                "outcome": kind,
                "tools": [
                    {
                        **tool,
                        "status": status,
                    }
                    for tool in failed_tools
                ],
            },
        )

    for turn in range(max_turns):
        if trace is not None:
            trace_messages, system_messages_omitted = _trace_messages(messages)
            trace(
                "chat_request",
                {
                    "message_count": len(messages),
                    "visible_message_count": len(trace_messages),
                    "system_messages_omitted": system_messages_omitted,
                    "estimated_tokens": len(
                        json.dumps(messages, ensure_ascii=False, default=str)
                    )
                    // 4,
                    "messages": trace_messages,
                },
            )
        try:
            result = chat.complete(messages, TOOL_SPECS)
        except OdaError as exc:
            if outcome is not None:
                outcome["kind"] = "chat_error"
            finish_with_outcome("chat_error")
            return f"[chat error] {exc.message}"
        if not result.tool_calls:
            content = (result.content or "").strip()
            if content.startswith("[clarify]"):
                if outcome is not None:
                    outcome["kind"] = "clarify"
                finish_with_outcome("clarify")
                return content[len("[clarify]"):].strip()
            if outcome is not None:
                outcome["kind"] = "answer"
            finish_with_outcome("answer")
            return result.content or ""
        if trace is not None:
            trace(
                "llm_tool_calls",
                {
                    "calls": [
                        {
                            "id": tc["id"],
                            "name": tc["function"]["name"],
                            "arguments": _trace_json_value(
                                tc["function"]["arguments"]
                            ),
                        }
                        for tc in result.tool_calls
                    ]
                },
            )
        assistant = {"role": "assistant", "content": result.content}
        if result.tool_calls:
            assistant["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["function"]["name"],
                        "arguments": tc["function"]["arguments"],
                    },
                }
                for tc in result.tool_calls
            ]
        messages.append(assistant)
        parsed = []
        for tc in result.tool_calls:
            name = tc["function"]["name"]
            try:
                arguments = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            parsed.append((tc["id"], name, arguments))

        if len(parsed) == 1:
            outcomes = [
                (
                    call_id,
                    name,
                    args,
                    _run_traced_tool(service, call_id, name, args, trace),
                )
                for call_id, name, args in parsed
            ]
        else:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(parsed), max_parallel_tools)
            ) as pool:
                future_map = {
                    pool.submit(
                        _run_traced_tool, service, call_id, name, args, trace
                    ): (call_id, name, args)
                    for call_id, name, args in parsed
                }
                outcomes = []
                for future in concurrent.futures.as_completed(future_map):
                    call_id, name, args = future_map[future]
                    outcomes.append((call_id, name, args, future.result()))

        order = {call_id: i for i, (call_id, _, _) in enumerate(parsed)}
        outcomes.sort(key=lambda item: order[item[0]])

        for call_id, name, arguments, tool_outcome in outcomes:
            if not tool_outcome.get("ok"):
                failed_tools.append(
                    {
                        "call_id": call_id,
                        "name": name,
                        "error_code": (tool_outcome.get("error") or {}).get(
                            "code", "failed"
                        ),
                    }
                )
            if attempts is not None:
                attempts.append(
                    {
                        "tool": name,
                        "arguments": arguments,
                        "ok": tool_outcome.get("ok"),
                        "error_code": (tool_outcome.get("error") or {}).get(
                            "code"
                        ),
                    }
                )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(
                        tool_outcome, ensure_ascii=False, default=str
                    ),
                }
            )
        if turn == max_turns - 1:
            messages.append({"role": "user", "content": WIND_DOWN_PROMPT})
            try:
                final = chat.complete(messages, [])
            except OdaError as exc:
                if outcome is not None:
                    outcome["kind"] = "chat_error"
                finish_with_outcome("chat_error")
                return f"[chat error] {exc.message}"
            if outcome is not None:
                outcome["kind"] = "wound_down"
            finish_with_outcome("wound_down")
            return final.content or "[no answer produced]"
    if outcome is not None:
        outcome["kind"] = "exhausted"
    finish_with_outcome("exhausted")
    return "max turns reached without a final answer"
