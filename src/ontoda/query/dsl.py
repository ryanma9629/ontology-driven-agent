"""The query_ontology JSON DSL (SPEC §6).

Shape::

    {
      "select": "Order",
      "where": {"customer.id": "c_123", "status": ["paid", "shipped"]},
      "traverse": [{"link": "customer", "project": ["name"]}],
      "project": ["amount"],
      "order_by": [{"property": "amount", "direction": "desc"}],
      "limit": 20,
      "offset": 0
    }

``where`` values are one of: a scalar (equality), a non-empty list (IN),
or an operator map with keys ``$eq``/``$ne``/``$gt``/``$lt``/``$gte``/
``$lte``/``$in``/``$contains``.
"""

from __future__ import annotations

import re
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_PATH_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_SINGLE_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PASCAL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")

_SCALAR_TYPES = (str, int, float, bool)
_OPS = {"$eq", "$ne", "$gt", "$lt", "$gte", "$lte", "$in", "$contains"}


def _validate_filter_value(path: str, cond: Any) -> None:
    if isinstance(cond, _SCALAR_TYPES):
        return
    if isinstance(cond, list):
        if not cond:
            raise ValueError(f"filter {path!r}: list must not be empty")
        for item in cond:
            if not isinstance(item, _SCALAR_TYPES):
                raise ValueError(
                    f"filter {path!r}: list items must be scalars, got {type(item).__name__}"
                )
        return
    if isinstance(cond, dict):
        if not cond:
            raise ValueError(f"filter {path!r}: operator map must not be empty")
        for op, value in cond.items():
            if op not in _OPS:
                raise ValueError(
                    f"filter {path!r}: unknown operator {op!r}; expected one of {sorted(_OPS)}"
                )
            if op == "$in":
                if not isinstance(value, list) or not value:
                    raise ValueError(f"filter {path!r}: $in expects a non-empty list of scalars")
                for item in value:
                    if not isinstance(item, _SCALAR_TYPES):
                        raise ValueError(f"filter {path!r}: $in items must be scalars")
            elif not isinstance(value, _SCALAR_TYPES):
                raise ValueError(f"filter {path!r}: operator {op} expects a scalar value")
        return
    raise ValueError(
        f"filter {path!r}: value must be a scalar, a non-empty list (IN), or an operator map, "
        f"got {type(cond).__name__}"
    )


class OrderBy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property: str
    direction: Literal["asc", "desc"] = "asc"

    @field_validator("property")
    @classmethod
    def _property_name(cls, v: str) -> str:
        if not _PATH_RE.match(v):
            raise ValueError(
                f"order_by property {v!r} must be a snake_case name or dotted path"
            )
        return v


class TraverseSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    link: str
    project: Optional[list[str]] = None
    select: Optional[Any] = None  # declared so it can be rejected with a clear message

    @model_validator(mode="after")
    def _v1_constraints(self) -> "TraverseSpec":
        if not _SINGLE_SNAKE_RE.match(self.link):
            raise ValueError(f"traverse link {self.link!r} must be snake_case")
        if self.select is not None:
            raise ValueError("'select' inside traverse is not supported in v1")
        if self.project is not None:
            for name in self.project:
                if not _SINGLE_SNAKE_RE.match(name):
                    raise ValueError(f"traverse project entry {name!r} must be snake_case")
        return self


AggregateFunction = Literal["sum", "avg", "count", "min", "max"]


class AggregateSpec(BaseModel):
    """One aggregate measure in an aggregation query (SPEC §6)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    function: AggregateFunction
    property_: Optional[str] = Field(
        None, alias="property", description="property path; optional only for count"
    )
    alias: Optional[str] = None  # defaults to {function}_{property} or "count"

    @model_validator(mode="after")
    def _check(self) -> "AggregateSpec":
        if self.property_ is None and self.function != "count":
            raise ValueError(f"aggregate '{self.function}' requires a 'property'")
        if self.property_ is not None and not _PATH_RE.match(self.property_):
            raise ValueError(
                f"aggregate property {self.property_!r} must be a dotted snake_case path"
            )
        if self.alias is not None and not _SINGLE_SNAKE_RE.match(self.alias):
            raise ValueError(f"aggregate alias {self.alias!r} must be snake_case")
        return self

    @property
    def effective_alias(self) -> str:
        if self.alias:
            return self.alias
        if self.property_ is None:
            return "count"
        return f"{self.function}_{self.property_}"


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")

    select: str
    where: dict[str, Any] = Field(default_factory=dict)
    traverse: list[TraverseSpec] = Field(default_factory=list)
    project: Optional[list[str]] = None
    group_by: list[str] = Field(default_factory=list)
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    having: dict[str, Any] = Field(default_factory=dict)
    order_by: list[OrderBy] = Field(default_factory=list)
    limit: int = Field(100, ge=1)
    offset: int = Field(0, ge=0)

    @field_validator("select")
    @classmethod
    def _select_name(cls, v: str) -> str:
        if not _PASCAL_RE.match(v):
            raise ValueError(f"select {v!r} must be a PascalCase object type name")
        return v

    @field_validator("project")
    @classmethod
    def _project_names(cls, v: Optional[list[str]]) -> Optional[list[str]]:
        if v is not None:
            for name in v:
                if not _SINGLE_SNAKE_RE.match(name):
                    raise ValueError(f"project entry {name!r} must be snake_case")
        return v

    @field_validator("where")
    @classmethod
    def _where(cls, v: dict[str, Any]) -> dict[str, Any]:
        for path, cond in v.items():
            if not _PATH_RE.match(path):
                raise ValueError(
                    f"filter path {path!r} must be a dotted snake_case path "
                    "(property or link.property)"
                )
            _validate_filter_value(path, cond)
        return v

    @field_validator("group_by")
    @classmethod
    def _group_by(cls, v: list[str]) -> list[str]:
        for path in v:
            if not _PATH_RE.match(path):
                raise ValueError(f"group_by entry {path!r} must be a dotted snake_case path")
        return v

    @field_validator("having")
    @classmethod
    def _having_syntax(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key, cond in v.items():
            _validate_filter_value(key, cond)
        return v

    @model_validator(mode="after")
    def _aggregate_mode(self) -> "Query":
        aggregated = bool(self.group_by or self.aggregate)
        if not aggregated:
            if self.having:
                raise ValueError("having requires group_by or aggregate")
            return self
        if self.project is not None:
            raise ValueError("project is not allowed together with group_by/aggregate")
        if self.traverse:
            raise ValueError("traverse is not allowed together with group_by/aggregate")
        aliases = [spec.effective_alias for spec in self.aggregate]
        if len(set(aliases)) != len(aliases):
            raise ValueError(f"aggregate aliases must be unique, got {aliases}")
        for key in self.having:
            if key not in aliases:
                raise ValueError(
                    f"having key {key!r} must be an aggregate alias: {sorted(aliases)}"
                )
        return self
