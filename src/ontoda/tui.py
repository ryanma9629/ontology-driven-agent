"""Textual TUI for the interactive demo agent (replaces the line REPL).

Layout: a scrollable conversation (Markdown answers), an optional trace
panel when verbose, and a bottom input. ``Conversation.ask`` runs in a
worker thread so the UI stays responsive; trace events are marshalled to
the trace panel via ``call_from_thread``.

The conversation is supplied by a factory ``(trace_callback) -> conversation``
so the TUI can hand the trace sink to the conversation at mount time.
"""

from __future__ import annotations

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
from textual.app import App, ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Footer, Header, Input, Markdown, RichLog, Static

from .demo import TracePrinter


class _TraceSink:
    """A stream whose writes are marshalled onto the Textual UI thread."""

    def __init__(self, app: App, widget: RichLog) -> None:
        self._app = app
        self._widget = widget

    def write(self, text: str) -> None:
        try:
            self._app.call_from_thread(self._widget.write, text)
        except Exception:
            pass

    def flush(self) -> None:
        pass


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
    ) -> None:
        super().__init__()
        self._factory = conversation_factory
        self._verbose_level = verbose_level
        self._conversation: Any = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal():
            yield VerticalScroll(id="conversation")
            yield RichLog(id="trace", markup=False, wrap=True)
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
            trace_cb = TracePrinter(level=self._verbose_level, stream=_TraceSink(self, trace))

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
        self._conversation_widget.mount(Markdown(answer))
        self._conversation_widget.scroll_end(animate=False)
        self._status.update("Ready")
        self._input.disabled = False
        self._input.focus()
