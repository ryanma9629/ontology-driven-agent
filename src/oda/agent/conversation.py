"""Conversation state and reference demo agent wrappers."""

from __future__ import annotations

import json
from typing import Callable, Optional

from ..application.service import OdaService
from ..runtime.config import DEFAULT_CONFIG, AgentConfig
from .chat import ChatClient
from .objectives import subgoal_guidance
from .prompts import SYSTEM_PROMPT
from .tool_runner import _complete_turn


def _last_query_items(messages: list[dict]) -> list[dict]:
    """The items of the most recent successful query_ontology result."""
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(message["content"])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        data = payload.get("data") if payload.get("ok") else None
        items = (data or {}).get("items")
        if isinstance(items, list):
            return items
    return []


def _last_grounding(messages: list[dict], checks: list[dict]) -> dict:
    """A user-facing summary of how the answer was produced."""
    grounding: dict = {
        "concepts": [],
        "rows": None,
        "truncated": False,
        "refs": 0,
    }
    for message in reversed(messages):
        if message.get("role") != "tool":
            continue
        try:
            payload = json.loads(message["content"])
        except (json.JSONDecodeError, TypeError, ValueError):
            continue
        data = payload.get("data") if payload.get("ok") else None
        if not isinstance(data, dict):
            continue
        cards = data.get("cards")
        if isinstance(cards, list) and cards:
            grounding["concepts"] = [c.get("name") for c in cards][:6]
        items = data.get("items")
        if isinstance(items, list):
            grounding["rows"] = len(items)
            grounding["truncated"] = bool(data.get("truncated"))
            grounding["refs"] = sum(
                1 for it in items if isinstance(it, dict) and "ref" in it
            )
    if checks:
        grounding["checks"] = {
            status: sum(1 for c in checks if c.get("status") == status)
            for status in ("verified", "contradicted", "unverifiable")
        }
    else:
        grounding["checks"] = None
    return grounding


class DemoAgent:
    """A minimal pull-based agent loop over the Oda tools.

    Each ``run`` call starts a fresh session (no memory between calls).
    Use ``Conversation`` for multi-turn dialogues.
    """

    def __init__(
        self,
        service: OdaService,
        chat: ChatClient,
        max_turns: Optional[int] = None,
        system_prompt: str = SYSTEM_PROMPT,
        trace: Optional[Callable[[str, dict], None]] = None,
        agent_config: Optional[AgentConfig] = None,
    ) -> None:
        agent_config = agent_config or DEFAULT_CONFIG.agent
        self._service = service
        self._chat = chat
        self._max_turns = (
            max_turns if max_turns is not None else agent_config.max_turns
        )
        self._max_parallel_tools = agent_config.max_parallel_tools
        self._system_prompt = system_prompt
        self._trace = trace
        self.last_outcome: str = ""
        self.last_attempts: list[dict] = []
        self.last_checks: list[dict] = []
        self.last_grounding: dict = {}

    def run(self, question: str) -> str:
        messages: list[dict] = [
            {"role": "system", "content": self._system_prompt},
            {"role": "user", "content": question},
        ]
        guidance = subgoal_guidance(question)
        if guidance is not None:
            messages.append({"role": "system", "content": guidance})
        outcome: dict = {}
        attempts: list[dict] = []
        answer = _complete_turn(
            self._service,
            self._chat,
            messages,
            self._max_turns,
            self._trace,
            outcome=outcome,
            attempts=attempts,
            max_parallel_tools=self._max_parallel_tools,
        )
        self.last_outcome = outcome.get("kind", "unknown")
        self.last_attempts = attempts
        self.last_checks = self._self_check(answer, messages)
        self.last_grounding = _last_grounding(messages, self.last_checks)
        return answer

    @staticmethod
    def _self_check(answer: str, messages: list[dict]) -> list[dict]:
        from .self_check import check_answer

        items = _last_query_items(messages)
        return check_answer(answer, items) if items else []


class Conversation:
    """A multi-turn pull-based dialogue over the Oda tools."""

    def __init__(
        self,
        service: OdaService,
        chat: ChatClient,
        max_turns: Optional[int] = None,
        system_prompt: str = SYSTEM_PROMPT,
        trace: Optional[Callable[[str, dict], None]] = None,
        agent_config: Optional[AgentConfig] = None,
    ) -> None:
        agent_config = agent_config or DEFAULT_CONFIG.agent
        self._service = service
        self._chat = chat
        self._max_turns = (
            max_turns if max_turns is not None else agent_config.max_turns
        )
        self._max_parallel_tools = agent_config.max_parallel_tools
        self._max_clarifications = agent_config.max_clarifications
        self._messages: list[dict] = [{"role": "system", "content": system_prompt}]
        self._trace = trace
        self.last_outcome: str = ""
        self.last_attempts: list[dict] = []
        self.last_checks: list[dict] = []
        self.last_grounding: dict = {}
        self._clarify_count: int = 0

    def ask(self, question: str) -> str:
        self._messages.append({"role": "user", "content": question})
        guidance_index: int | None = None
        guidance = subgoal_guidance(question)
        if guidance is not None:
            guidance_index = len(self._messages)
            self._messages.append({"role": "system", "content": guidance})
        outcome: dict = {}
        attempts: list[dict] = []
        answer = _complete_turn(
            self._service,
            self._chat,
            self._messages,
            self._max_turns,
            self._trace,
            outcome=outcome,
            attempts=attempts,
            max_parallel_tools=self._max_parallel_tools,
        )
        kind = outcome.get("kind", "unknown")
        if kind == "clarify":
            self._clarify_count += 1
            if self._clarify_count > self._max_clarifications:
                kind = "answer"
            self._messages.append(
                {"role": "assistant", "content": f"[clarify] {answer}"}
            )
        else:
            self._messages.append({"role": "assistant", "content": answer})
        if guidance_index is not None:
            del self._messages[guidance_index]
        self.last_outcome = kind
        self.last_attempts = attempts
        self.last_checks = DemoAgent._self_check(answer, self._messages)
        self.last_grounding = _last_grounding(self._messages, self.last_checks)
        return answer
