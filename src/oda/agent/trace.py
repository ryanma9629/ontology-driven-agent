"""Compact CLI trace rendering for the reference Agent."""

from __future__ import annotations

from typing import Any

class TracePrinter:
    """Compact CLI lifecycle trace; Web owns all expandable detail views."""

    def __init__(self, stream: Any = None) -> None:
        import sys

        self._stream = stream or sys.stderr
        self._n = 0

    def _line(self, text: str) -> None:
        self._stream.write(text + "\n")

    def __call__(self, kind: str, payload: dict) -> None:
        if kind not in {"chat_request", "tool_started", "tool_finished", "trace_status"}:
            return
        self._n += 1
        n = self._n
        if kind == "tool_started":
            self._line(f"\u2502 [{n}] \u25b6 tool {payload.get('name')} [{payload.get('call_id')}]")
        elif kind == "tool_finished":
            result = payload.get("result") or {}
            if not result.get("ok"):
                code = (result.get("error") or {}).get("code", "failed")
                failure_status = payload.get("failure_status") or "pending"
                summary = f"{code} ({failure_status})"
            else:
                data = result.get("data") or {}
                name = payload.get("name")
                if name == "recall_ontology":
                    summary = f"{len(data.get('cards') or [])} cards"
                elif name == "query_ontology":
                    summary = f"{len(data.get('items') or [])} rows" + (
                        " (truncated)" if data.get("truncated") else ""
                    )
                elif name == "plan_query":
                    workflow = data.get("workflow") or {}
                    summary = (
                        f"{len(workflow.get('steps') or [])} workflow steps"
                        if workflow.get("steps")
                        else f"{len(data.get('candidates') or [])} candidates"
                    )
                elif name == "relate":
                    summary = f"{len(data.get('paths') or [])} paths"
                elif name == "property_values":
                    summary = f"{len(data.get('values') or [])} values"
                elif name == "sample":
                    summary = f"{len(data.get('items') or [])} rows"
                elif name == "list_concepts":
                    summary = f"{len(data.get('concepts') or [])} concepts"
                else:
                    summary = "ok"
            self._line(
                f"\u2502 [{n}] \u25c0 result {payload.get('name')} "
                f"[{payload.get('call_id')}] \u2192 {summary}"
            )
        elif kind == "chat_request":
            hidden = payload.get("system_messages_omitted", 0)
            suffix = f" ({hidden} system hidden, " if hidden else " ("
            self._line(
                f"\u2502 [{n}] \u2192 LLM: {payload.get('message_count')} messages"
                f"{suffix}~{payload.get('estimated_tokens')} tokens)"
            )
        elif kind == "trace_status":
            for tool in payload.get("tools") or []:
                self._line(
                    f"\u2502 [{n}] {tool.get('status')} {tool.get('name')} "
                    f"[{tool.get('call_id')}] after {payload.get('outcome')} "
                    f"({tool.get('error_code')})"
                )
        elif kind == "recall":
            cards = payload.get("cards", [])
            summary = ", ".join(f"{c['name']}({c['score']:.2f})" for c in cards)
            self._line(
                f"\u2502 [{n}] \U0001F3AF recall_ontology({payload.get('query')!r})\n"
                f"\u2502     \u2514\u2500 recalled {len(cards)} cards: {summary}"
            )
            if self.level >= 2 and cards:
                for c in cards:
                    self._line(
                        f"\u2502         - {c['name']}: {c.get('description', '')}"
                    )
        elif kind == "query":
            self._line(
                f"\u2502 [{n}] \U0001F4BE query_ontology(DSL: {json.dumps(payload.get('dsl'), ensure_ascii=False)})"
            )
            self._line(f"\u2502     \u2514\u2500 SQL: {payload.get('sql')}")
            if self.level >= 3:
                self._line(f"\u2502     \u2514\u2500 literal SQL: {payload.get('sql_literal')}")
            self._line(
                f"\u2502     \u2514\u2500 returned {payload.get('rows')} rows"
                + (" (truncated)" if payload.get("truncated") else "")
            )
            if self.level >= 2:
                for item in (payload.get("items") or [])[:5]:
                    self._line(f"\u2502         {json.dumps(item, ensure_ascii=False, default=str)}")
        elif kind == "expand":
            self._line(f"\u2502 [{n}] \U0001F4D6 expand({payload.get('concept')!r}) \u2192 definition")
        elif kind == "relate":
            self._line(
                f"\u2502 [{n}] \U0001F517 relate({payload.get('a')!r}, {payload.get('b')!r}) "
                f"\u2192 {payload.get('paths')} paths"
            )
        elif kind == "property_values":
            prop = payload.get("property") or "(all)"
            self._line(
                f"\u2502 [{n}] \U0001F4CB property_values({payload.get('concept')!r}, {prop!r}) "
                f"\u2192 {payload.get('values_count', payload.get('value_count', 0))} values"
            )
            if self.level >= 2:
                for v in (payload.get("values") or [])[:10]:
                    self._line(f"\u2502         {v.get('value')} = {v.get('count')}")
        elif kind == "sample":
            self._line(
                f"\u2502 [{n}] \U0001F50D sample({payload.get('concept')!r}) "
                f"\u2192 {payload.get('rows')} rows"
            )
            if self.level >= 2:
                for item in (payload.get("items") or [])[:3]:
                    self._line(f"\u2502         {json.dumps(item, ensure_ascii=False, default=str)}")
        elif kind == "action":
            result = payload.get("result", {})
            detail = (
                f"rows={result.get('rows')}"
                if result.get("rows") is not None
                else f"rowcount={result.get('rowcount')}"
            )
            self._line(
                f"\u2502 [{n}] \u26a1 invoke_action({payload.get('concept')}.{payload.get('action')} "
                f"key={payload.get('key')}) \u2192 {detail}"
            )
        self._stream.flush()
