"""Backend-neutral executable Rule plan nodes."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ..abox.query.dsl import Query
from ..tbox.rules import RuleOutcomeDef, RuleResultDef, RuleSetOperator


@dataclass(frozen=True)
class QueryNode:
    id: str
    query: Query
    scope_bindings: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class DependencyRuleNode:
    id: str
    rule: str
    inputs: Mapping[str, Any]


@dataclass(frozen=True)
class SetNode:
    id: str
    operator: RuleSetOperator
    inputs: tuple[str, ...]


RulePlanNode = QueryNode | DependencyRuleNode | SetNode


@dataclass(frozen=True)
class RulePlan:
    rule: str
    subject: str
    subject_key_parts: tuple[str, ...]
    nodes: tuple[RulePlanNode, ...]
    result_step: str
    assessed_step: str | None
    result_binding: RuleResultDef
    bound_inputs: Mapping[str, Any]
    outcome: RuleOutcomeDef


__all__ = [
    "DependencyRuleNode",
    "QueryNode",
    "RulePlan",
    "RulePlanNode",
    "SetNode",
]
