"""Textual TUI for the interactive demo agent (replaces the line REPL).

Layout: a scrollable conversation (Markdown answers), an optional trace
panel when verbose, and a bottom input. ``Conversation.ask`` runs in a
worker thread so the UI stays responsive; trace events are marshalled to
the trace panel via ``call_from_thread``.

The conversation is supplied by a factory ``(trace_callback) -> conversation``
so the TUI can hand the trace sink to the conversation at mount time.
"""

from __future__ import annotations

import json
import os
from collections.abc import MutableMapping

from typing import Any, Callable, Optional


def _configure_kitty_protocol(
    environ: MutableMapping[str, str] | None = None,
) -> None:
    """Disable the kitty keyboard protocol on iTerm2.

    iTerm2 mis-encodes IME-committed CJK when the "associated text" flag is on
    (iTerm2 #12177): the CSI-u sequence it sends is malformed, so Textual fails
    to parse it and re-issues the raw codepoint digits as literal text (e.g.
    "你好" shows up as digits and spaces). Falling back to the legacy UTF-8
    input path keeps the IME working. An explicit ``TEXTUAL_DISABLE_KITTY_KEY``
    (set to anything) is always respected.
    """
    env = os.environ if environ is None else environ
    if (
        env.get("TERM_PROGRAM") == "iTerm.app"
        and "TEXTUAL_DISABLE_KITTY_KEY" not in env
    ):
        env["TEXTUAL_DISABLE_KITTY_KEY"] = "1"


# Must run before the first ``textual`` import below: Textual reads
# ``TEXTUAL_DISABLE_KITTY_KEY`` once, at ``textual.constants`` import time.
_configure_kitty_protocol()

from rich.markup import escape
from rich.syntax import Syntax
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Header, Input, Markdown, RichLog, Static


class _TraceRenderer:
    """Renders structured trace events into the trace panel with color.

    Consumes the same ``(kind, payload)`` events as ``TracePrinter`` but
    renders them as pretty, colored entries: JSON payloads are indented and
    syntax-highlighted, summaries carry colored icons and metadata. Invoked
    from the conversation worker thread; marshalled to the UI thread.
    """

    def __init__(self, app: App, widget: RichLog, level: int = 1) -> None:
        self._app = app
        self._widget = widget
        self.level = max(0, level)
        self._n = 0

    def __call__(self, kind: str, payload: dict) -> None:
        try:
            self._app.call_from_thread(self._render, kind, payload)
        except Exception:
            pass

    def _json(self, value: Any) -> Any:
        """Pretty JSON with syntax highlighting; plain text as fallback."""
        try:
            parsed = json.loads(value) if isinstance(value, str) else value
            return Syntax(
                json.dumps(parsed, indent=2, ensure_ascii=False, default=str),
                "json",
                theme="default",
                word_wrap=True,
            )
        except Exception:
            return Text(str(value), style="dim")

    def _head(self, icon: str, name: str, *detail: tuple[str, str]) -> Text:
        parts: list[Any] = [
            (f"│ [{self._n}] ", "dim"),
            (f"{icon} ", "dim"),
            (name, "bold cyan"),
        ]
        for text, style in detail:
            parts.append((text, style))
        return Text.assemble(*parts)

    def _render(self, kind: str, payload: dict) -> None:
        self._n += 1
        log = self._widget

        if kind == "llm_tool_calls":
            for call in payload.get("calls", []):
                args = call.get("arguments") or ""
                log.write(
                    Text.assemble(
                        (f"│ [{self._n}] ", "dim"),
                        ("⚙️ ", "dim"),
                        ("tool call ", "bold"),
                        (call["name"], "bold cyan"),
                    )
                )
                if args:
                    log.write(self._json(args))
                log.write(Text(""))

        elif kind == "chat_request":
            log.write(
                Text.assemble(
                    (f"│ [{self._n}] ", "dim"),
                    ("→ LLM: ", "dim"),
                    (str(payload.get("message_count", "?")), "bold"),
                    (" messages", "dim"),
                    (" (~", "dim"),
                    (f"{payload.get('estimated_tokens', '?')}", "yellow"),
                    (" tokens)", "dim"),
                )
            )
            if self.level >= 3 and payload.get("messages") is not None:
                log.write(self._json(payload["messages"]))
            log.write(Text(""))

        elif kind == "recall":
            cards = payload.get("cards", [])
            log.write(
                self._head(
                    "🎯", "recall_ontology", (f"({payload.get('query')!r})", "dim")
                )
            )
            summary = ", ".join(f"{c['name']}({c['score']:.2f})" for c in cards)
            log.write(
                Text.assemble(
                    ("   └─ ", "dim"),
                    (f"recalled {len(cards)} cards: {summary}", "green"),
                )
            )
            if self.level >= 2:
                for c in cards:
                    log.write(
                        Text.assemble(
                            ("   └─   ", "dim"),
                            (c["name"], "bold"),
                            (f"  {c.get('description', '')}", "dim"),
                        )
                    )
            log.write(Text(""))

        elif kind == "query":
            log.write(self._head("💾", "query_ontology"))
            dsl = payload.get("dsl")
            if dsl:
                log.write(
                    Text.assemble(
                        ("   ├─ DSL: ", "dim"),
                        (json.dumps(dsl, ensure_ascii=False), "bold"),
                    )
                )
            sql = payload.get("sql")
            if sql:
                log.write(Text.assemble(("   ├─ SQL: ", "dim"), (str(sql), "green")))
            if self.level >= 3 and payload.get("sql_literal"):
                log.write(
                    Text.assemble(
                        ("   ├─ literal SQL: ", "dim"),
                        (str(payload["sql_literal"]), "green"),
                    )
                )
            tail = Text.assemble(
                ("   └─ returned ", "dim"),
                (str(payload.get("rows", "?")), "bold green"),
                (" rows", "dim"),
            )
            if payload.get("truncated"):
                tail.append(" (truncated)", "bold yellow")
            log.write(tail)
            if self.level >= 2 and payload.get("items"):
                log.write(self._json(payload["items"]))
            log.write(Text(""))

        elif kind == "expand":
            log.write(
                self._head(
                    "📖",
                    "expand",
                    (f"({payload.get('concept')!r}) → definition", "dim"),
                )
            )
            log.write(Text(""))

        elif kind == "relate":
            log.write(
                self._head(
                    "🔗",
                    "relate",
                    (f"({payload.get('a')!r}, {payload.get('b')!r})", "dim"),
                    (f" → {payload.get('paths')} paths", "yellow"),
                )
            )
            log.write(Text(""))

        elif kind == "property_values":
            prop = payload.get("property") or "(all)"
            log.write(
                self._head(
                    "📋",
                    "property_values",
                    (f"({payload.get('concept')!r}, {prop!r})", "dim"),
                    (
                        " → "
                        f"{payload.get('values_count', payload.get('value_count', 0))}"
                        " values",
                        "yellow",
                    ),
                )
            )
            if self.level >= 2:
                for v in (payload.get("values") or [])[:10]:
                    log.write(
                        Text.assemble(
                            ("   └─ ", "dim"),
                            (str(v.get("value")), "bold"),
                            (f" = {v.get('count')}", "dim"),
                        )
                    )
            log.write(Text(""))

        elif kind == "sample":
            log.write(
                self._head(
                    "🔍",
                    "sample",
                    (f"({payload.get('concept')!r})", "dim"),
                    (f" → {payload.get('rows')} rows", "yellow"),
                )
            )
            if self.level >= 2 and payload.get("items"):
                items = payload["items"]
                log.write(self._json(items[:5] if isinstance(items, list) else items))
            log.write(Text(""))

        elif kind == "action":
            result = payload.get("result", {})
            detail = (
                f"rows={result.get('rows')}"
                if result.get("rows") is not None
                else f"rowcount={result.get('rowcount')}"
            )
            log.write(
                Text.assemble(
                    (f"│ [{self._n}] ", "dim"),
                    ("⚡ ", "dim"),
                    ("invoke_action", "bold yellow"),
                    (f" {payload.get('concept')}.{payload.get('action')}", "bold"),
                    (f" key={payload.get('key')} → {detail}", "dim"),
                )
            )
            log.write(Text(""))


class OntodaTUI(App):
    TITLE = "Ontoda"
    SUB_TITLE = "ontology-driven agent demo"

    CSS = """
    #conversation { border: round $primary; padding: 0 1; }
    #trace { border: round $secondary; padding: 0 1; display: none; }
    #status { height: 1; color: $text-muted; }
    #input { dock: bottom; }
    """

    def __init__(
        self,
        conversation_factory: Callable[[Optional[Callable[[str, dict], None]]], Any],
        verbose_level: int = 0,
        trace_max_lines: Optional[int] = None,
    ) -> None:
        from .config import DEFAULT_CONFIG

        super().__init__()
        self._factory = conversation_factory
        self._verbose_level = verbose_level
        self._trace_max_lines = (
            trace_max_lines
            if trace_max_lines is not None
            else DEFAULT_CONFIG.tui.trace_max_lines
        )
        self._conversation: Any = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            yield VerticalScroll(id="conversation")
            yield RichLog(id="trace", markup=False, wrap=True, max_lines=self._trace_max_lines)
        yield Static("", id="status")
        yield Input(placeholder="Ask about the ontology (Ctrl+C to quit)", id="input")
        yield Footer()

    def on_mount(self) -> None:
        self._conversation_widget = self.query_one("#conversation", VerticalScroll)
        self._status = self.query_one("#status", Static)
        self._input = self.query_one("#input", Input)

        trace_cb: Optional[Callable[[str, dict], None]] = None
        if self._verbose_level > 0:
            trace = self.query_one("#trace", RichLog)
            trace.display = True
            trace_cb = _TraceRenderer(self, trace, level=self._verbose_level)

        self._conversation = self._factory(trace_cb)
        self._status.update("Ready — ask a question about the ontology.")
        self._input.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        question = event.value.strip()
        if not question:
            return
        event.input.value = ""
        self._input.disabled = True
        self._status.update("thinking…")
        self._conversation_widget.mount(Static(f"[b]You:[/b] {escape(question)}", markup=True))
        self._conversation_widget.scroll_end(animate=False)
        self.run_worker(lambda: self._answer(question), thread=True)

    def _answer(self, question: str) -> None:
        try:
            answer = self._conversation.ask(question)
        except Exception as exc:  # noqa: BLE001 — surface failures in the UI
            answer = f"[error] {exc}"
        self.call_from_thread(self._show_answer, question, answer)

    def _show_answer(self, question: str, answer: str) -> None:
        is_clarify = getattr(self._conversation, "last_outcome", "") == "clarify"
        if is_clarify:
            self._conversation_widget.mount(
                Static(f"[bold yellow]❓ {escape(answer)}[/bold yellow]", markup=True)
            )
        else:
            self._conversation_widget.mount(Markdown(answer))
            checks = getattr(self._conversation, "last_checks", None) or []
            status_widget = _checks_line(checks)
            if status_widget is not None:
                self._conversation_widget.mount(status_widget)
            grounding = getattr(self._conversation, "last_grounding", None) or {}
            block = _grounding_block(grounding)
            if block is not None:
                self._conversation_widget.mount(block)
        self._conversation_widget.scroll_end(animate=False)
        self._status.update("Ready")
        self._input.disabled = False
        self._input.focus()


def _grounding_block(grounding: dict):
    """A small user-facing 'how this answer was produced' section."""
    concepts = grounding.get("concepts") or []
    rows = grounding.get("rows")
    if rows is None and not concepts:
        return None

    segments: list[Any] = [("━━ 依据 ━━\n", "dim")]
    if concepts:
        segments.append(("概念: ", "dim"))
        segments.append((" · ".join(concepts), ""))
        segments.append("\n")
    if rows is not None:
        row_text = f"查询: {rows} 行"
        if grounding.get("truncated"):
            row_text += " (截断)"
        segments.append((row_text, "green"))
        if grounding.get("refs"):
            segments.append((f" · 引用 {grounding['refs']} 行", "cyan"))
        segments.append("\n")
    checks = grounding.get("checks")
    if checks:
        pieces = []
        if checks.get("verified"):
            pieces.append((f"✓ {checks['verified']} 已验证", "green"))
        if checks.get("contradicted"):
            pieces.append((f"✗ {checks['contradicted']} 矛盾", "bold red"))
        if checks.get("unverifiable"):
            pieces.append((f"~ {checks['unverifiable']} 未验证", "dim"))
        if pieces:
            segments.append(("自检: ", "dim"))
            for i, (text, style) in enumerate(pieces):
                if i:
                    segments.append((" · ", "dim"))
                segments.append((text, style))
            segments.append("\n")
    return Static(Text.assemble(*segments))


def _checks_line(checks: list[dict]):
    """A colored one-line summary of the answer self-check results."""
    if not checks:
        return None
    by_status: dict[str, list[dict]] = {}
    for check in checks:
        by_status.setdefault(check["status"], []).append(check)

    segments: list[Any] = [("self-check: ", "dim")]
    for i, status in enumerate(("verified", "contradicted", "unverifiable")):
        group = by_status.get(status)
        if not group:
            continue
        if len(segments) > 1:
            segments.append((" · ", "dim"))
        style = {"verified": "green", "contradicted": "bold red", "unverifiable": "dim"}[status]
        segments.append((f"{'✓' if status == 'verified' else '✗' if status == 'contradicted' else '~'} {len(group)} {status}", style))
    result = Text.assemble(*segments)
    for check in by_status.get("contradicted", []):
        result.append(
            f"\n  ✗ {check['value']} ≠ {check['evidence']} — claim may be wrong",
            "bold red",
        )
    return Static(result)
