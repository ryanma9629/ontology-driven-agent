"""CLI trace rendering for the reference Agent."""

from __future__ import annotations

import json
from typing import Any


class TracePrinter:
    """CLI lifecycle trace.

    ``level=1`` prints compact event summaries.
    ``level=2`` also prints display-safe JSON payload details, roughly matching
    the Web trace panel's expandable details in a terminal-friendly form.
    """

    def __init__(self, stream: Any = None, level: int = 1) -> None:
        import sys

        self._stream = stream or sys.stderr
        self._n = 0
        self._level = max(1, min(int(level), 2))

    def _line(self, text: str) -> None:
        self._stream.write(text + "\n")

    def _detail(self, payload: dict) -> None:
        if self._level < 2:
            return
        text = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
        max_chars = 12000
        if len(text) > max_chars:
            text = text[:max_chars] + "\n... <truncated>"
        self._line("│     detail:")
        for line in text.splitlines():
            self._line(f"│       {line}")

    def __call__(self, kind: str, payload: dict) -> None:
        if kind not in {"chat_request", "llm_tool_calls", "tool_started", "tool_finished", "trace_status"}:
            return
        if kind == "llm_tool_calls" and self._level < 2:
            return
        self._n += 1
        n = self._n
        if kind == "tool_started":
            self._line(f"\u2502 [{n}] \u25b6 tool {payload.get('name')} [{payload.get('call_id')}]")
            self._detail(payload)
        elif kind == "tool_finished":
            result = payload.get("result") or {}
            if not result.get("ok"):
                code = (result.get("error") or {}).get("code", "failed")
                failure_status = payload.get("failure_status") or "pending"
                error = result.get("error") or {}
                details = error.get("details") or {}
                if code == "rule_evaluation_incomplete":
                    summary = (
                        f"{code} ({failure_status}; {details.get('rule', 'Rule')}; "
                        f"{details.get('reason', 'incomplete')})"
                    )
                else:
                    summary = f"{code} ({failure_status})"
            else:
                data = result.get("data") or {}
                name = payload.get("name")
                if name == "find_ontology_entities":
                    summary = f"{len(data.get('cards') or [])} cards"
                elif name == "query_abox":
                    summary = f"{len(data.get('items') or [])} rows" + (
                        " (truncated)" if data.get("truncated") else ""
                    )
                elif name == "plan_abox_query":
                    workflow = data.get("workflow") or {}
                    summary = (
                        f"{len(workflow.get('steps') or [])} workflow steps"
                        if workflow.get("steps")
                        else f"{len(data.get('candidates') or [])} candidates"
                    )
                elif name == "find_entity_paths":
                    summary = f"{len(data.get('paths') or [])} paths"
                elif name == "inspect_abox":
                    if "items" in data:
                        summary = f"{len(data.get('items') or [])} rows"
                    elif "values" in data:
                        summary = f"{len(data.get('values') or [])} values"
                    elif "properties" in data:
                        summary = f"{len(data.get('properties') or {})} properties"
                    elif "stats" in data:
                        stats = data.get("stats")
                        summary = (
                            f"{len(stats)} stats"
                            if isinstance(stats, dict) and "row_count" not in stats
                            else "stats"
                        )
                    else:
                        summary = "ok"
                elif name == "list_ontology_entities":
                    concepts = len(data.get("concepts") or [])
                    domains = len(data.get("domains") or [])
                    summary = f"{concepts} concepts" + (f", {domains} domains" if domains else "")
                elif name == "evaluate_rule":
                    rule = data.get("rule", "Rule")
                    decisions = data.get("decisions")
                    if isinstance(decisions, list):
                        states: dict[str, int] = {}
                        for decision in decisions:
                            state = str((decision or {}).get("state", "unknown"))
                            states[state] = states.get(state, 0) + 1
                        state_summary = ", ".join(
                            f"{count} {state}" for state, count in states.items()
                        ) or "0 decisions"
                    else:
                        state_summary = f"{len(data.get('matches') or [])} matches"
                    steps = len((data.get("explanation") or {}).get("steps") or [])
                    summary = f"{rule}: {state_summary}; {steps} steps"
                else:
                    summary = "ok"
            self._line(
                f"\u2502 [{n}] \u25c0 result {payload.get('name')} "
                f"[{payload.get('call_id')}] \u2192 {summary}"
            )
            self._detail(payload)
        elif kind == "chat_request":
            hidden = payload.get("system_messages_omitted", 0)
            suffix = f" ({hidden} system hidden, " if hidden else " ("
            self._line(
                f"\u2502 [{n}] \u2192 LLM: {payload.get('message_count')} messages"
                f"{suffix}~{payload.get('estimated_tokens')} tokens)"
            )
            self._detail(payload)
        elif kind == "llm_tool_calls":
            calls = payload.get("calls") or []
            summary = ", ".join(
                f"{call.get('name')} [{call.get('id')}]" for call in calls
            ) or "-"
            self._line(f"\u2502 [{n}] \u21bb LLM tool calls: {summary}")
            self._detail(payload)
        elif kind == "trace_status":
            for tool in payload.get("tools") or []:
                self._line(
                    f"\u2502 [{n}] {tool.get('status')} {tool.get('name')} "
                    f"[{tool.get('call_id')}] after {payload.get('outcome')} "
                    f"({tool.get('error_code')})"
                )
            self._detail(payload)
        self._stream.flush()
