"""Grounded query planning (SPEC §7: the ``plan_abox_query`` tool).

``PlanHints`` is the structured anchor the model supplies alongside a
natural-language intent; the semantic layer grounds it against the T-Box
and compiles validated candidate DSLs. The model does the semantic
judgment; this layer does the translation and guarantees syntactic
validity (ADR-0007: nothing is injected — candidates are only returned).

Task planning/decomposition itself is the agent's job (the agent IS the
LLM), so there is no ``plan_task`` classifier here — see ADR-0009's
boundary: the service provides deterministic primitives, the model plans.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..abox.query.dsl import AggregateSpec, CompareSpec, GroupByItem, OrderBy, TopNSpec


class WorkflowBinding(BaseModel):
    """A dependency binding between two compiled workflow steps."""

    model_config = ConfigDict(extra="forbid")

    from_step: str = Field(min_length=1)
    from_path: str = Field(min_length=1)
    to_filter: str = Field(min_length=1)
    mode: Literal["scalar", "in", "not_in"] = "scalar"


class WorkflowStep(BaseModel):
    """One explicit query-planning step inside a dependent workflow."""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    intent: Optional[str] = None
    depends_on: list[str] = Field(default_factory=list)
    bindings: list[WorkflowBinding] = Field(default_factory=list)
    concepts: list[str] = Field(default_factory=list)
    path: list[str] = Field(default_factory=list)
    group_by: list[GroupByItem] = Field(default_factory=list)
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    where: dict[str, Any] = Field(default_factory=dict)
    having: dict[str, Any] = Field(default_factory=dict)
    compare: Optional[CompareSpec] = None
    where_compare: dict[str, Any] = Field(default_factory=dict)
    top_n: Optional[TopNSpec] = None
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int = Field(20, ge=1)


class PlanHints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    concepts: list[str] = Field(default_factory=list)  # anchor object types
    path: list[str] = Field(default_factory=list)  # optional concept chain (overrides relate)
    group_by: list[GroupByItem] = Field(default_factory=list)  # property paths or structured group keys
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    where: dict[str, Any] = Field(default_factory=dict)
    having: dict[str, Any] = Field(default_factory=dict)  # aggregate aliases only
    compare: Optional[CompareSpec] = None
    where_compare: dict[str, Any] = Field(default_factory=dict)
    top_n: Optional[TopNSpec] = None
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int = Field(20, ge=1)
    workflow: list[WorkflowStep] = Field(default_factory=list)
