"""Tests for the Textual TUI (interactive demo shell).

The conversation is injected as a fake so no LLM or database is touched.
``run_test`` drives the app in an isolated event loop via ``asyncio.run``.
"""

from __future__ import annotations

import asyncio

from textual.widgets import Markdown, RichLog, Static

from ontoda.tui import OntodaTUI, _TraceRenderer, _configure_kitty_protocol


class _FakeConversation:
    def __init__(self, trace_cb=None):
        self.trace_cb = trace_cb
        self.questions = []

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return "# Answer\n\nThe answer is **42**."


class _TracingConversation:
    """Emits a couple of structured trace events while answering."""

    def __init__(self, trace_cb):
        self.trace_cb = trace_cb
        self.questions = []

    def ask(self, question: str) -> str:
        self.questions.append(question)
        self.trace_cb(
            "recall",
            {
                "query": "albums",
                "cards": [
                    {"name": "Album", "score": 0.87, "description": "music album"}
                ],
            },
        )
        self.trace_cb(
            "query",
            {
                "dsl": {"select": "InvoiceLine", "limit": 10},
                "sql": "SELECT * FROM invoice_line LIMIT 11",
                "rows": 10,
                "truncated": True,
                "items": [{"track.album.title": "Minha Historia", "total_sold": 27}],
            },
        )
        return "# Answer"


def test_submit_question_mounts_answer() -> None:
    made = {}

    def factory(trace_cb):
        made["trace_cb"] = trace_cb
        made["conv"] = _FakeConversation(trace_cb)
        return made["conv"]

    async def run() -> None:
        app = OntodaTUI(factory)
        async with app.run_test() as pilot:
            # Ready state on mount.
            assert str(app.query_one("#status", Static).render()) == (
                "Ready — ask a question about the ontology."
            )
            assert "conv" in made
            assert "trace_cb" in made

            input_widget = app.query_one("#input")
            input_widget.value = "How many tracks?"
            await pilot.press("enter")

            # The user's message is echoed immediately.
            assert any(
                "How many tracks?" in str(w.render()) for w in app.query(Static)
            )

            # The answer lands once the worker thread completes.
            for _ in range(200):
                if app.query(Markdown):
                    break
                await asyncio.sleep(0.01)
            assert made["conv"].questions == ["How many tracks?"]
            markdowns = list(app.query(Markdown))
            assert markdowns, "answer Markdown was not mounted"
            rendered = "".join(
                str(w.render())
                for w in list(app.query(Markdown)) + list(app.query(Static))
            )
            assert "42" in rendered

            # Input is re-enabled and focused after the answer.
            assert input_widget.disabled is False

    asyncio.run(run())


class _SelfCheckingConversation:
    """Answers with a fixed self-check summary (no real queries)."""

    def __init__(self, trace_cb=None):
        self.trace_cb = trace_cb
        self.questions = []
        self.last_checks = [
            {"value": 27, "hint": "sold", "status": "verified", "evidence": "total_sold"},
            {"value": 25, "hint": "sold", "status": "contradicted", "evidence": "total_sold"},
            {"value": 1991, "hint": "released", "status": "unverifiable", "evidence": None},
        ]

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return "# Answer\n\nDone."


def test_answer_self_check_line_rendered() -> None:
    made = {}

    def factory(trace_cb):
        made["conv"] = _SelfCheckingConversation(trace_cb)
        return made["conv"]

    async def run() -> None:
        app = OntodaTUI(factory)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#input")
            input_widget.value = "how many?"
            await pilot.press("enter")
            for _ in range(200):
                if made["conv"].questions:
                    break
                await asyncio.sleep(0.01)
            echo = "".join(
                str(w.render()) for w in app.query("#conversation Static")
            )
            assert "self-check" in echo
            assert "1 verified" in echo
            assert "1 contradicted" in echo
            assert "1 unverifiable" in echo
            assert "may be wrong" in echo

    asyncio.run(run())


def test_kitty_protocol_disabled_on_iterm2() -> None:
    env = {"TERM_PROGRAM": "iTerm.app"}
    _configure_kitty_protocol(env)
    assert env["TEXTUAL_DISABLE_KITTY_KEY"] == "1"


def test_kitty_protocol_respects_explicit_choice() -> None:
    env = {"TERM_PROGRAM": "iTerm.app", "TEXTUAL_DISABLE_KITTY_KEY": "0"}
    _configure_kitty_protocol(env)
    assert env["TEXTUAL_DISABLE_KITTY_KEY"] == "0"


def test_kitty_protocol_untouched_on_other_terminals() -> None:
    env = {"TERM_PROGRAM": "Apple_Terminal"}
    _configure_kitty_protocol(env)
    assert "TEXTUAL_DISABLE_KITTY_KEY" not in env


def test_verbose_enables_trace_renderer() -> None:
    made = {}

    def factory(trace_cb):
        made["trace_cb"] = trace_cb
        return _FakeConversation(trace_cb)

    async def run() -> None:
        app = OntodaTUI(factory, verbose_level=2)
        async with app.run_test():
            assert isinstance(made["trace_cb"], _TraceRenderer)
            assert app.query_one("#trace", RichLog).display is True

    asyncio.run(run())


def test_trace_panel_renders_formatted_colored_events() -> None:
    """Trace events appear as structured, colored entries (not raw JSON soup)."""
    made = {}

    def factory(trace_cb):
        made["trace_cb"] = trace_cb
        return _TracingConversation(trace_cb)

    async def run() -> None:
        app = OntodaTUI(factory, verbose_level=2)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#input")
            input_widget.value = "top albums?"
            await pilot.press("enter")

            trace = app.query_one("#trace", RichLog)
            for _ in range(200):
                if trace.lines:
                    break
                await asyncio.sleep(0.01)
            text = "\n".join(str(s.text) for s in trace.lines)

            # Summaries carry the tool name and colored metadata.
            assert "recall_ontology" in text
            assert "Album" in text
            assert "query_ontology" in text
            assert "SQL" in text
            assert "truncated" in text
            # JSON is pretty-printed (indented) instead of one-line soup.
            assert '"total_sold": 27' in text

    asyncio.run(run())


def test_echo_escapes_markup_and_preserves_cjk() -> None:
    """User input containing markup metacharacters or CJK is echoed verbatim."""
    made = {}

    def factory(trace_cb):
        made["conv"] = _FakeConversation(trace_cb)
        return made["conv"]

    question = "查一下 [测试] 占比 50%[x]"

    async def run() -> None:
        app = OntodaTUI(factory)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#input")
            input_widget.value = question
            await pilot.press("enter")

            echo = "".join(
                str(w.render()) for w in app.query("#conversation Static")
            )
            # The raw brackets must survive rendering, not be eaten as markup.
            assert "查一下 [测试] 占比 50%[x]" in echo

            for _ in range(200):
                if made["conv"].questions:
                    break
                await asyncio.sleep(0.01)
            assert made["conv"].questions == [question]

    asyncio.run(run())



class _ClarifyingConversation:
    """Answers with a clarification question (last_outcome = clarify)."""

    def __init__(self, trace_cb=None):
        self.trace_cb = trace_cb
        self.questions = []
        self.last_outcome = "clarify"
        self.last_checks = []
        self.last_grounding = {}

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return "Do you mean the Invoice or the Customer?"


class _GroundedConversation:
    """Answers with a full grounding summary (concepts/query/refs/checks)."""

    def __init__(self, trace_cb=None):
        self.trace_cb = trace_cb
        self.questions = []
        self.last_outcome = "answer"
        self.last_checks = []
        self.last_grounding = {
            "concepts": ["Album", "InvoiceLine"],
            "rows": 10,
            "truncated": True,
            "refs": 4,
            "checks": {"verified": 1, "contradicted": 0, "unverifiable": 2},
        }

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return "# Answer\n\nDone."


def test_clarification_rendered_as_prompt() -> None:
    made = {}

    def factory(trace_cb):
        made["conv"] = _ClarifyingConversation(trace_cb)
        return made["conv"]

    async def run() -> None:
        app = OntodaTUI(factory)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#input")
            input_widget.value = "what is the total?"
            await pilot.press("enter")
            for _ in range(200):
                if made["conv"].questions:
                    break
                await asyncio.sleep(0.01)
            echo = "".join(
                str(w.render()) for w in app.query("#conversation Static")
            )
            assert "Invoice or the Customer" in echo
            # a clarification is a prompt, not an answer: no Markdown mounted
            assert not app.query(Markdown)

    asyncio.run(run())


def test_grounding_block_rendered() -> None:
    made = {}

    def factory(trace_cb):
        made["conv"] = _GroundedConversation(trace_cb)
        return made["conv"]

    async def run() -> None:
        app = OntodaTUI(factory)
        async with app.run_test() as pilot:
            input_widget = app.query_one("#input")
            input_widget.value = "top albums?"
            await pilot.press("enter")
            for _ in range(200):
                if made["conv"].questions:
                    break
                await asyncio.sleep(0.01)
            echo = "".join(
                str(w.render()) for w in app.query("#conversation Static")
            )
            assert "依据" in echo
            assert "Album" in echo
            assert "10 行" in echo
            assert "引用 4 行" in echo
            assert "已验证" in echo

    asyncio.run(run())
