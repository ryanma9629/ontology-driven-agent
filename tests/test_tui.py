"""Tests for the Textual TUI (interactive demo shell).

The conversation is injected as a fake so no LLM or database is touched.
``run_test`` drives the app in an isolated event loop via ``asyncio.run``.
"""

from __future__ import annotations

import asyncio

from textual.widgets import Markdown, RichLog, Static

from ontoda.tui import OntodaTUI, _configure_kitty_protocol


class _FakeConversation:
    def __init__(self, trace_cb=None):
        self.trace_cb = trace_cb
        self.questions = []

    def ask(self, question: str) -> str:
        self.questions.append(question)
        return "# Answer\n\nThe answer is **42**."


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


def test_verbose_enables_trace_sink() -> None:
    made = {}

    def factory(trace_cb):
        made["trace_cb"] = trace_cb
        return _FakeConversation(trace_cb)

    async def run() -> None:
        app = OntodaTUI(factory, verbose_level=2)
        async with app.run_test():
            assert made["trace_cb"] is not None
            assert app.query_one("#trace", RichLog).display is True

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

