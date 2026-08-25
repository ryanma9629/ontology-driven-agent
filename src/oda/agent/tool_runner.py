"""Tool execution loop for the reference Oda agent."""

from __future__ import annotations

import concurrent.futures
import json
import logging
from typing import Any, Callable, Optional

from pydantic import ValidationError

from ..application.service import OdaService
from ..runtime.config import DEFAULT_CONFIG
from ..errors import OdaError, repair_hint
from .chat import ChatClient
from .prompts import TOOL_SPECS, WIND_DOWN_PROMPT

logger = logging.getLogger(__name__)


def _run_tool(service: OdaService, name: str, arguments: dict) -> dict:
    """Execute one tool; failures are returned as data, never raised."""
    try:
        if name == "recall_ontology":
            data = service.recall(**arguments)
        elif name == "expand":
            data = service.expand(arguments["concept"])
        elif name == "query_ontology":
            query, include_refs = _normalize_query_arguments(arguments)
            data = service.query(
                query,
                arguments.get("cursor"),
                arguments.get("digest", True),
                include_refs,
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
        elif name == "ontology_domains":
            data = service.domains()
        elif name == "relate":
            data = service.relate(arguments["concept_a"], arguments["concept_b"])
        elif name == "property_lookup":
            data = service.property_lookup(arguments["property"])
        elif name == "list_concepts":
            data = service.list_concepts(arguments.get("domain"))
        elif name == "column_stats":
            data = service.column_stats(
                arguments["concept"], arguments.get("property")
            )
        elif name == "property_values":
            data = service.property_values(
                arguments["concept"],
                arguments.get("property"),
                arguments.get("limit", 50),
            )
        elif name == "sample":
            data = service.sample(arguments["concept"], arguments.get("limit", 5))
        elif name == "plan_query":
            data = service.plan_query(arguments["intent"], arguments.get("hints"))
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
        return {
            "ok": False,
            "error": {"code": exc.code, "message": exc.message, "hint": hint},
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


def _normalize_query_arguments(arguments: dict) -> tuple[dict, bool]:
    """Accept common agent placement mistakes without changing the DSL contract.

    The public query_ontology tool expects include_refs as a top-level tool
    argument. LLMs frequently place it inside the Query DSL object instead. Lift
    it out before Pydantic validates Query(extra="forbid").
    """
    query = arguments["query"]
    include_refs = arguments.get("include_refs", False)
    if isinstance(query, dict) and "include_refs" in query:
        query = dict(query)
        misplaced = query.pop("include_refs")
        if "include_refs" not in arguments:
            include_refs = misplaced
    return query, bool(include_refs)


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
        service_events.append({"kind": kind, "payload": payload})

    with service.trace_listener(collect):
        outcome = _run_tool(service, name, arguments)
        workflow = (
            (outcome.get("data") or {}).get("workflow")
            if outcome.get("ok")
            else None
        )
        if name == "plan_query" and workflow:
            enriched = dict(outcome)
            enriched["data"] = {
                **outcome["data"],
                "execution": _execute_query_workflow(service, workflow["steps"]),
            }
            outcome = enriched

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


def _execute_query_workflow(service: OdaService, steps: list[dict]) -> dict:
    """Execute validated workflow steps, resolving predecessor bindings."""
    completed: dict[str, dict] = {}
    rendered: list[dict] = []
    for step in steps:
        dsl = json.loads(json.dumps(step["dsl"]))
        skip_reason: Optional[str] = None
        for binding in step.get("bindings") or []:
            if not isinstance(binding, dict):
                return {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "message": (
                            f"workflow step {step['id']!r}: bindings must be "
                            "objects with from_step, from_path, and to_filter"
                        ),
                    },
                }
            missing = [
                field for field in ("from_step", "from_path", "to_filter")
                if field not in binding
            ]
            if missing:
                return {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "message": (
                            f"workflow step {step['id']!r}: binding missing "
                            f"required field(s): {missing}"
                        ),
                    },
                }
            source_step = binding["from_step"]
            from_path = binding["from_path"]
            source = completed.get(source_step, {}).get("items") or []
            mode = binding.get("mode", "scalar")
            if mode not in {"scalar", "in"}:
                return {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "message": (
                            f"workflow step {step['id']!r}: binding mode must be "
                            "'scalar' or 'in'"
                        ),
                    },
                }
            if not source:
                message = (
                    f"workflow step {step['id']!r}: source step {source_step} "
                    f"returned 0 rows; cannot bind {from_path!r}"
                )
                if mode == "in":
                    skip_reason = message
                    break
                return {
                    "ok": False,
                    "error": {
                        "code": "workflow_binding_empty_source",
                        "message": message,
                        "details": {
                            "step": step["id"],
                            "source_step": source_step,
                            "from_path": from_path,
                        },
                    },
                }
            if from_path not in source[0]:
                available_paths = sorted(source[0])
                return {
                    "ok": False,
                    "error": {
                        "code": "workflow_binding_path_missing",
                        "message": (
                            f"workflow step {step['id']!r}: source step {source_step} "
                            f"does not expose {from_path!r}; available paths: "
                            f"{available_paths}"
                        ),
                        "details": {
                            "step": step["id"],
                            "source_step": source_step,
                            "from_path": from_path,
                            "available_paths": available_paths,
                        },
                    },
                }
            if mode == "in":
                values = [
                    row[from_path]
                    for row in source
                    if from_path in row and row[from_path] is not None
                ]
                if not values:
                    skip_reason = (
                        f"workflow step {step['id']!r}: source step {source_step} "
                        f"had no non-null values for {from_path!r}"
                    )
                    break
                dsl.setdefault("where", {})[binding["to_filter"]] = {"$in": values}
            else:
                dsl.setdefault("where", {})[binding["to_filter"]] = source[0][
                    from_path
                ]
        if skip_reason is not None:
            skipped = {
                "items": [],
                "truncated": False,
                "skipped": True,
                "skip_reason": skip_reason,
            }
            completed[step["id"]] = skipped
            rendered.append({"id": step["id"], "dsl": dsl, **skipped})
            continue
        try:
            result = service.query(dsl, include_refs=True)
        except OdaError as exc:
            return {
                "ok": False,
                "error": {
                    "code": exc.code,
                    "message": f"workflow step {step['id']!r}: {exc.message}",
                },
            }
        completed[step["id"]] = result
        rendered.append(
            {
                "id": step["id"],
                "dsl": dsl,
                "items": result["items"],
                "truncated": result.get("truncated", False),
            }
        )
    return {"ok": True, "data": {"steps": rendered}}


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
