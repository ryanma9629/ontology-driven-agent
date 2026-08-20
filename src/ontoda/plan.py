"""Grounded query planning (SPEC §7: the ``plan_query`` tool).

``PlanHints`` is the structured anchor the model supplies alongside a
natural-language intent; the semantic layer grounds it against the T-Box
and compiles validated candidate DSLs. The model does the semantic
judgment; this layer does the translation and guarantees syntactic
validity (ADR-0007: nothing is injected — candidates are only returned).
"""

from __future__ import annotations

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from .query.dsl import AggregateSpec, OrderBy, TopNSpec


class PlanHints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    concepts: list[str] = Field(default_factory=list)  # anchor object types
    path: list[str] = Field(default_factory=list)  # optional concept chain (overrides relate)
    group_by: list[str] = Field(default_factory=list)  # property paths
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    filter: dict[str, Any] = Field(default_factory=dict)
    top_n: Optional[TopNSpec] = None
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int = Field(20, ge=1)


_FALLBACK = (
    "If this step fails or the plan no longer fits the data, abandon the "
    "remaining skeleton and continue with your own tool calls."
)

_ANALYSIS_KEYWORDS = (
    "compare", "comparison", "versus", " vs ", "rank", "ranking", "top",
    "distribution", "trend", "breakdown", "group", "aggregate", "average",
    "difference", "spend", "revenue",
    "\u6bd4\u8f83", "\u5bf9\u6bd4", "\u6392\u540d", "\u6392\u5e8f", "\u5206\u5e03",
    "\u5360\u6bd4", "\u8d8b\u52bf", "\u6700\u591a", "\u6700\u5c11", "\u5dee\u5f02",
    "\u54ea\u4e2a", "\u524d\u51e0",
)

import re

_ASSERTION_RE = re.compile(
    r"\b(?:is|are|does|has|whether|check|confirm|verify|correct)\b"
)
_ASSERTION_CN = ("\u662f\u5426", "\u6709\u6ca1\u6709", "\u662f\u4e0d\u662f", "\u9a8c\u8bc1", "\u6838\u5bf9")

_LOOKUP_KEYWORDS = (
    "list", "find", "show", "who", "which", "what", "get", "select",
    "\u5217\u51fa", "\u67e5\u627e", "\u67e5\u8be2", "\u54ea\u4e9b", "\u8c01", "\u4ec0\u4e48",
)


def _classify(goal: str) -> str:
    lowered = goal.lower()
    if _ASSERTION_RE.search(lowered) or any(k in goal for k in _ASSERTION_CN):
        return "assertion"
    for keyword in _ANALYSIS_KEYWORDS:
        if keyword in lowered:
            return "analysis"
    for keyword in _LOOKUP_KEYWORDS:
        if keyword in lowered:
            return "lookup"
    return "unknown"


def plan_task(goal: str) -> dict:
    """Return a deterministic tool-step skeleton for a natural-language goal.

    The planner classifies the goal and emits a flat sequence of tool calls
    (analysis / assertion / lookup), each with a description and a fallback
    note. It does NOT execute anything — the model reviews the skeleton and
    fills the ``None`` arguments (concepts, values, claims) before running.
    """
    goal_type = _classify(goal)

    if goal_type == "analysis":
        steps = [
            {
                "step": 1,
                "tool": "recall_ontology",
                "args": {"query": goal, "top_k": 8},
                "description": "discover the object types involved in the goal",
                "on_failure": _FALLBACK,
            },
            {
                "step": 2,
                "tool": "relate",
                "args": {"concept_a": None, "concept_b": None},
                "description": "if two or more concepts were found, find the link chain between the two most relevant ones",
                "on_failure": _FALLBACK,
            },
            {
                "step": 3,
                "tool": "property_values",
                "args": {"concept": None, "property": None},
                "description": "enumerate the values of the grouping/filter property so you never guess",
                "on_failure": _FALLBACK,
            },
            {
                "step": 4,
                "tool": "plan_query",
                "args": {"intent": goal, "hints": None},
                "description": "compile the intent into validated candidate DSLs (pass the discovered concepts/path as hints)",
                "on_failure": _FALLBACK,
            },
            {
                "step": 5,
                "tool": "query_ontology",
                "args": {"query": None, "digest": True},
                "description": "execute the chosen candidate (or a corrected one)",
                "on_failure": _FALLBACK,
            },
            {
                "step": 6,
                "tool": "verify",
                "args": {"query": None, "claims": None},
                "description": "re-check the headline number(s) before answering",
                "on_failure": _FALLBACK,
            },
        ]
    elif goal_type == "assertion":
        steps = [
            {
                "step": 1,
                "tool": "recall_ontology",
                "args": {"query": goal, "top_k": 5},
                "description": "discover the concepts the claim is about",
                "on_failure": _FALLBACK,
            },
            {
                "step": 2,
                "tool": "plan_query",
                "args": {"intent": goal, "hints": None},
                "description": "compile the claim into a candidate query",
                "on_failure": _FALLBACK,
            },
            {
                "step": 3,
                "tool": "query_ontology",
                "args": {"query": None, "digest": True},
                "description": "fetch the actual value",
                "on_failure": _FALLBACK,
            },
            {
                "step": 4,
                "tool": "verify",
                "args": {"query": None, "claims": None},
                "description": "verify the claim against the fetched value",
                "on_failure": _FALLBACK,
            },
        ]
    elif goal_type == "lookup":
        steps = [
            {
                "step": 1,
                "tool": "recall_ontology",
                "args": {"query": goal, "top_k": 5},
                "description": "discover the object type to query",
                "on_failure": _FALLBACK,
            },
            {
                "step": 2,
                "tool": "query_ontology",
                "args": {"query": None, "digest": True},
                "description": "fetch the instances (add where filters from the goal)",
                "on_failure": _FALLBACK,
            },
        ]
    else:  # unknown
        steps = [
            {
                "step": 1,
                "tool": None,
                "args": {},
                "description": "no template matches; answer using your own judgment and the available tools",
                "on_failure": _FALLBACK,
            }
        ]

    return {"goal_type": goal_type, "steps": steps}
