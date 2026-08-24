"""Lightweight multi-objective detection for the reference demo agent."""

from __future__ import annotations

import re


_FOLLOW_UP_QUESTION_RE = re.compile(
    r"\s*,?\s+(?:and|also)\s+"
    r"(?=(?:who|what|which|where|when|why|how|does|do|did|is|are|can|should|could|would)\b)",
    re.IGNORECASE,
)


def split_objectives(question: str) -> list[str]:
    """Return ordered sub-goals when a user request clearly asks several things.

    The splitter is deliberately conservative. It handles explicit question
    punctuation and common English follow-up question patterns, but returns an
    empty list for a single analytical question so the model is not forced into
    artificial structure.
    """
    text = " ".join(question.strip().split())
    if not text:
        return []

    parts = [
        part.strip(" \t\r\n?.？！;；")
        for part in re.split(r"[?？;；]+", text)
        if part.strip(" \t\r\n?.？！;；")
    ]
    if len(parts) == 1:
        parts = [
            part.strip(" \t\r\n?.？！;；")
            for part in _FOLLOW_UP_QUESTION_RE.split(text.rstrip(" ?？"))
            if part.strip(" \t\r\n?.？！;；")
        ]

    if len(parts) < 2:
        return []
    return parts


def subgoal_guidance(question: str) -> str | None:
    """Build a system instruction that keeps multi-question answers complete."""
    objectives = split_objectives(question)
    if len(objectives) < 2:
        return None
    checklist = "\n".join(f"{index}. {objective}" for index, objective in enumerate(objectives, 1))
    return (
        "Sub-goals checklist: the user's request contains multiple sub-goals. "
        "Work through them in order, using earlier results for dependent later "
        "steps when needed.\n"
        f"{checklist}\n"
        "In the final answer, include a concise sub-goal/result structure that "
        "covers every item above. If one item cannot be answered from available "
        "T-Box/A-Box evidence, say that under that item. Do not answer only the "
        "first sub-goal."
    )
