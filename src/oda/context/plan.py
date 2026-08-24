"""Grounded query planning (SPEC §7: the ``plan_query`` tool).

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

from typing import Any, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..abox.query.dsl import AggregateSpec, GroupByItem, OrderBy, TopNSpec


class PlanHints(BaseModel):
    model_config = ConfigDict(extra="forbid")

    concepts: list[str] = Field(default_factory=list)  # anchor object types
    path: list[str] = Field(default_factory=list)  # optional concept chain (overrides relate)
    group_by: list[GroupByItem] = Field(default_factory=list)  # property paths or structured group keys
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    filter: dict[str, Any] = Field(default_factory=dict)
    top_n: Optional[TopNSpec] = None
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int = Field(20, ge=1)
    workflow: list[dict[str, Any]] = Field(default_factory=list)
