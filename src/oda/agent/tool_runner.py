"""Tool execution loop for the reference Oda agent."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
from typing import Any, Callable, Optional

from pydantic import ValidationError
import sqlglot
from sqlglot import errors as sqlglot_errors

from ..application.service import OdaService
from ..errors import OdaError, repair_hint
from ..runtime.config import DEFAULT_CONFIG
from ..transport.tool_arguments import normalize_tool_arguments
from .chat import ChatClient
from .prompts import TOOL_SPECS, WIND_DOWN_PROMPT

logger = logging.getLogger(__name__)


_REPAIR_DIRECTIVES = {
    "fanout_aggregate_requires_preaggregation": (
        "Pre-aggregate by the root key in a CTE, aggregate a child measure, or use "
        "COUNT(DISTINCT root_key) before the to-many Link fan-out."
    ),
    "semantic_from_required": (
        "Give the final SELECT a FROM semantic Model AS alias or CTE AS alias; scalar subqueries "
        "alone are not a valid query root."
    ),
    "physical_execution_failed": (
        "Use a simpler portable Modeled SQL expression or query shape, re-check public Models and "
        "Properties, and do not repeat the same physical execution path."
    ),
    "public_property_required": (
        "Re-read the referenced Model and use only declared public Properties. If the name is a Link, "
        "use it only as source.link = target_alias in query_abox, never as an inspectable Property."
    ),
    "canonical_link_required": (
        "Rewrite the relationship with one declared public Link predicate: "
        "source.link = target_alias. Re-read the source Model's Links if the role is uncertain."
    ),
    "relation_alias_required": "Give every Model and CTE an explicit AS alias before referencing it.",
    "projection_alias_required": "Give every SELECT projection an explicit AS output_label.",
    "wildcard_projection_unsupported": (
        "List each needed public Property explicitly; SELECT * is not supported by Modeled SQL."
    ),
    "parameter_binding_required": (
        "Pass every named :parameter in the separate parameters object, with no missing or surplus names."
    ),
    "semantic_type_alignment_required": (
        "Compare compatible semantic types; use a typed literal or explicit portable CAST when conversion is intended."
    ),
    "grouping_expression_required": (
        "Add each non-aggregate projected expression to GROUP BY, or project only direct qualified GROUP BY Properties."
    ),
    "portable_expression_required": (
        "Replace dialect-specific operators with an allowlisted portable expression; use CONCAT(...) instead of ||."
    ),
    "derived_relation_only": (
        "Stage Model results in a CTE or subquery, then join typed Derived Relations by compatible "
        "output columns; never join a Model directly to a Derived Relation."
    ),
    "expression_property_values_unsupported": (
        "Do not enumerate values for this expression Property; use inspect_abox with stats or sample instead."
    ),
    "schema_mapping_required": (
        "Do not retry an equivalent Link query. Preserve available evidence and re-check the ontology before "
        "choosing an independent route."
    ),
}
_GROUNDING_TOOLS = frozenset(
    {
        "find_ontology_entities",
        "get_ontology_entity",
        "get_modeled_sql_recipe",
        "find_entity_paths",
        "find_properties",
        "list_ontology_entities",
    }
)


def _query_route_fingerprint(arguments: dict) -> str | None:
    """Return a private, formatting-insensitive fingerprint for one query route.

    This is deliberately an execution-local control value: it is never added to
    tool results or traces.  When a statement cannot be parsed, the controller
    leaves it unguarded rather than risking a false equivalence match.
    """
    source = arguments.get("sql")
    if not isinstance(source, str) or not source.strip():
        return None
    try:
        normalized = sqlglot.parse_one(source, read="postgres").sql(dialect="postgres", pretty=False)
    except sqlglot_errors.SqlglotError:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class _RepairController:
    """Keep repair guidance and retry limits local to one agent turn."""

    def __init__(self) -> None:
        self._streaks: dict[tuple[str, str, str], int] = {}
        self._open_classes_by_route: dict[str, set[str]] = {}

    def guard(self, name: str, arguments: dict) -> dict | None:
        if name != "query_abox":
            return None
        fingerprint = _query_route_fingerprint(arguments)
        if fingerprint is None:
            return None
        blocked = sorted(self._open_classes_by_route.get(fingerprint, ()))
        if not blocked:
            return None
        return {
            "ok": False,
            "error": {
                "code": "repair_guard",
                "message": "a repeated query strategy is blocked until the ontology is re-checked",
                "hint": (
                    "Use get_ontology_entity, find_entity_paths, find_properties, or ontology discovery before "
                    "another query_abox call; alternatively answer only from successful evidence already gathered."
                ),
                "details": {
                    "repair_class": "strategy_reset_required",
                    "blocked_repair_classes": blocked,
                },
                "repair": {
                    "circuit": "open",
                    "blocked_repair_classes": blocked,
                    "next_step": "Re-check the ontology or answer from gathered evidence; do not retry the same query route.",
                },
            },
        }

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        """Attach bounded repair guidance and open/clear the query circuit."""
        if outcome.get("ok"):
            if name in _GROUNDING_TOOLS:
                self._open_classes_by_route.clear()
            if name == "query_abox":
                fingerprint = _query_route_fingerprint(arguments)
                if fingerprint is not None:
                    self._open_classes_by_route.pop(fingerprint, None)
                    self._streaks = {
                        key: count for key, count in self._streaks.items() if key[2] != fingerprint
                    }
            return

        error = outcome.get("error")
        if not isinstance(error, dict) or error.get("code") == "repair_guard":
            return
        details = error.get("details")
        repair_class = details.get("repair_class") if isinstance(details, dict) else None
        if not isinstance(repair_class, str) or repair_class not in _REPAIR_DIRECTIVES:
            return

        fingerprint = _query_route_fingerprint(arguments) if name == "query_abox" else ""
        if name == "query_abox" and fingerprint is None:
            attempt = 1
            opens_circuit = False
        else:
            key = (name, repair_class, fingerprint)
            attempt = self._streaks.get(key, 0) + 1
            self._streaks[key] = attempt
            opens_circuit = repair_class == "schema_mapping_required" or attempt >= 2
            if opens_circuit and name == "query_abox":
                self._open_classes_by_route.setdefault(fingerprint, set()).add(repair_class)
        error["repair"] = {
            "class": repair_class,
            "attempt": attempt,
            "max_equivalent_retries": 0 if repair_class == "schema_mapping_required" else 1,
            "circuit": "open" if opens_circuit and name == "query_abox" else "closed",
            "next_step": _REPAIR_DIRECTIVES[repair_class],
        }


def _run_guarded_tool(
    call_id: str,
    name: str,
    arguments: dict,
    outcome: dict,
    trace: Optional[Callable[[str, dict], None]],
) -> dict:
    """Record a controller-blocked tool call without dispatching it to the service."""
    if trace is not None:
        trace("tool_started", {"call_id": call_id, "name": name, "arguments": arguments})
        trace(
            "tool_finished",
            {
                "call_id": call_id,
                "name": name,
                "result": outcome,
                "service_events": [],
                "failure_status": "pending",
            },
        )
    return outcome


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
    if kind == "get_modeled_sql_recipe":
        return {
            "kind": kind,
            "payload": {
                "recipe": payload.get("recipe"),
                "root_model": payload.get("root_model"),
                "link_path": payload.get("link_path"),
            },
        }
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
        elif name == "get_modeled_sql_recipe":
            link_path = arguments.get("link_path")
            if link_path is None:
                data = service.modeled_sql_recipe(arguments["recipe"], arguments["root_model"])
            else:
                data = service.modeled_sql_recipe(
                    arguments["recipe"], arguments["root_model"], link_path
                )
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
    except Exception:  # noqa: BLE001 - the model should see failures as data
        logger.exception("tool %s failed", name)
        return {
            "ok": False,
            "error": {"code": "internal_error", "message": "internal error"},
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
    successful_query = False
    repair_controller = _RepairController()

    def finish_with_outcome(kind: str) -> None:
        if trace is None or not failed_tools:
            return
        status = "recovered" if kind in {"answer", "answer_after_turn_budget", "clarify", "wound_down"} else "fatal"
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

        guarded: list[tuple[str, str, dict, dict]] = []
        runnable: list[tuple[str, str, dict]] = []
        for call_id, name, arguments in parsed:
            guarded_outcome = repair_controller.guard(name, arguments)
            if guarded_outcome is None:
                runnable.append((call_id, name, arguments))
            else:
                guarded.append((call_id, name, arguments, guarded_outcome))

        if len(runnable) == 1:
            outcomes = [
                (
                    call_id,
                    name,
                    args,
                    _run_traced_tool(service, call_id, name, args, trace),
                )
                for call_id, name, args in runnable
            ]
        elif runnable:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(runnable), max_parallel_tools)
            ) as pool:
                future_map = {
                    pool.submit(
                        _run_traced_tool, service, call_id, name, args, trace
                    ): (call_id, name, args) for call_id, name, args in runnable
                }
                outcomes = []
                for future in concurrent.futures.as_completed(future_map):
                    call_id, name, args = future_map[future]
                    outcomes.append((call_id, name, args, future.result()))
        else:
            outcomes = []

        outcomes.extend(
            (call_id, name, arguments, _run_guarded_tool(call_id, name, arguments, outcome, trace))
            for call_id, name, arguments, outcome in guarded
        )

        order = {call_id: i for i, (call_id, _, _) in enumerate(parsed)}
        outcomes.sort(key=lambda item: order[item[0]])

        for call_id, name, arguments, tool_outcome in outcomes:
            repair_controller.observe(name, arguments, tool_outcome)
            if name == "query_abox" and tool_outcome.get("ok") is True:
                successful_query = True
            if not tool_outcome.get("ok"):
                error = tool_outcome.get("error") or {}
                details = error.get("details") if isinstance(error, dict) else None
                failed = {
                    "call_id": call_id,
                    "name": name,
                    "error_code": error.get("code", "failed"),
                }
                if isinstance(details, dict) and isinstance(details.get("repair_class"), str):
                    failed["repair_class"] = details["repair_class"]
                failed_tools.append(failed)
            if attempts is not None:
                error = tool_outcome.get("error") or {}
                details = error.get("details") if isinstance(error, dict) else None
                attempt = {
                    "tool": name,
                    "arguments": arguments,
                    "ok": tool_outcome.get("ok"),
                    "error_code": error.get("code"),
                }
                if isinstance(details, dict) and isinstance(details.get("repair_class"), str):
                    attempt["repair_class"] = details["repair_class"]
                attempts.append(attempt)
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
                outcome["kind"] = "answer_after_turn_budget" if successful_query else "wound_down"
            finish_with_outcome("answer_after_turn_budget" if successful_query else "wound_down")
            return final.content or "[no answer produced]"
    if outcome is not None:
        outcome["kind"] = "exhausted"
    finish_with_outcome("exhausted")
    return "max turns reached without a final answer"
