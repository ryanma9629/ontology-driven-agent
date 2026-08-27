"""The query_abox JSON DSL (SPEC §6).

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
``$lte``/``$in``/``$not_in``/``$contains``/``$is_null``/``$not_null``. Link paths can
use relationship operators ``$exists``/``$empty``.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_PATH_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)*$")
_SINGLE_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_PASCAL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")

_SCALAR_TYPES = (str, int, float, bool, Decimal, date, datetime, time, UUID)
_OPS = {
    "$eq",
    "$ne",
    "$gt",
    "$lt",
    "$gte",
    "$lte",
    "$in",
    "$not_in",
    "$contains",
    "$is_null",
    "$not_null",
    "$exists",
    "$empty",
}
_BOOL_OPS = {"$is_null", "$not_null", "$exists", "$empty"}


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
            if op in _BOOL_OPS:
                if not isinstance(value, bool):
                    raise ValueError(f"filter {path!r}: operator {op} expects a boolean value")
            elif op in {"$in", "$not_in"}:
                if not isinstance(value, list) or not value:
                    raise ValueError(
                        f"filter {path!r}: {op} expects a non-empty list of scalars"
                    )
                for item in value:
                    if not isinstance(item, _SCALAR_TYPES):
                        raise ValueError(f"filter {path!r}: {op} items must be scalars")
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


AggregateFunction = Literal["sum", "avg", "count", "min", "max", "median"]


class AggregateSpec(BaseModel):
    """One aggregate measure in an aggregation query (SPEC §6)."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    function: AggregateFunction
    property_: Optional[str] = Field(
        None, alias="property", description="property path; optional only for count"
    )
    distinct: bool = False  # e.g. COUNT(DISTINCT property)
    alias: Optional[str] = None  # defaults to {function}_{property} or "count"

    @model_validator(mode="after")
    def _check(self) -> "AggregateSpec":
        if self.property_ is None and self.function != "count":
            raise ValueError(f"aggregate '{self.function}' requires a 'property'")
        if self.function == "median" and self.property_ is None:
            raise ValueError("aggregate 'median' requires a 'property'")
        if self.property_ is None and self.distinct:
            raise ValueError("distinct requires a 'property' (COUNT(DISTINCT x))")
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
        return f"{self.function}_{self.property_.replace('.', '_')}"


class TopNSpec(BaseModel):
    """Top-N per group (window function) in an aggregation query (SPEC §6)."""

    model_config = ConfigDict(extra="forbid")

    partition_by: list[str] = Field(default_factory=list)  # group key paths
    order_by: list[OrderBy] = Field(default_factory=list)  # aliases or group keys
    per_group: int = Field(..., ge=1)

    @field_validator("partition_by")
    @classmethod
    def _partition_paths(cls, v: list[str]) -> list[str]:
        for path in v:
            if not _PATH_RE.match(path):
                raise ValueError(
                    f"top_n partition_by entry {path!r} must be a dotted snake_case path"
                )
        return v

    @model_validator(mode="after")
    def _requires_order(self) -> "TopNSpec":
        if not self.order_by:
            raise ValueError("top_n requires at least one order_by entry")
        return self


class DateBucketSpec(BaseModel):
    """A safe temporal grouping expression for aggregation queries."""

    model_config = ConfigDict(extra="forbid")

    property: str
    grain: Literal["day", "month", "quarter", "year"]
    alias: str

    @model_validator(mode="after")
    def _check(self) -> "DateBucketSpec":
        if not _PATH_RE.match(self.property):
            raise ValueError(
                f"date_bucket property {self.property!r} must be a dotted snake_case path"
            )
        if not _SINGLE_SNAKE_RE.match(self.alias):
            raise ValueError(f"date_bucket alias {self.alias!r} must be snake_case")
        return self


class GroupBySpec(BaseModel):
    """One structured group key."""

    model_config = ConfigDict(extra="forbid")

    date_bucket: DateBucketSpec


GroupByItem = str | GroupBySpec


def group_by_key(item: GroupByItem) -> str:
    return item if isinstance(item, str) else item.date_bucket.alias


class CompareSpec(BaseModel):
    """A safe cross-row metric comparison.

    ``between`` compares one metric for the same entity at two explicit time
    points. ``previous_period`` compares every row with the immediately
    preceding row for the same entity ordered by the time property.
    """

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    entity: str
    time: str
    metric: str
    mode: Literal["between", "previous_period"]
    from_: Optional[Any] = Field(None, alias="from")
    to: Optional[Any] = None
    start_alias: str = "start_value"
    end_alias: str = "end_value"
    previous_alias: str = "previous_value"
    current_alias: str = "current_value"
    delta_alias: str = "delta"
    delta_rate_alias: Optional[str] = "delta_rate"

    @model_validator(mode="after")
    def _check(self) -> "CompareSpec":
        for field_name in ("entity", "time", "metric"):
            value = getattr(self, field_name)
            if not _PATH_RE.match(value):
                raise ValueError(f"compare {field_name} {value!r} must be a dotted snake_case path")
        for field_name in (
            "start_alias",
            "end_alias",
            "previous_alias",
            "current_alias",
            "delta_alias",
            "delta_rate_alias",
        ):
            value = getattr(self, field_name)
            if value is not None and not _SINGLE_SNAKE_RE.match(value):
                raise ValueError(f"compare {field_name} {value!r} must be snake_case")
        if self.mode == "between" and (self.from_ is None or self.to is None):
            raise ValueError("compare mode 'between' requires 'from' and 'to'")
        return self

    @property
    def output_aliases(self) -> list[str]:
        if self.mode == "between":
            aliases = [self.start_alias, self.end_alias, self.delta_alias]
        else:
            aliases = [self.previous_alias, self.current_alias, self.delta_alias]
        if self.delta_rate_alias is not None:
            aliases.append(self.delta_rate_alias)
        return aliases


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")

    select: str
    where: dict[str, Any] = Field(default_factory=dict)
    traverse: list[TraverseSpec] = Field(default_factory=list)
    project: Optional[list[str]] = None
    group_by: list[GroupByItem] = Field(default_factory=list)
    aggregate: list[AggregateSpec] = Field(default_factory=list)
    having: dict[str, Any] = Field(default_factory=dict)
    top_n: Optional[TopNSpec] = None
    compare: Optional[CompareSpec] = None
    where_compare: dict[str, Any] = Field(default_factory=dict)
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
    def _group_by(cls, v: list[GroupByItem]) -> list[GroupByItem]:
        for item in v:
            if isinstance(item, str) and not _PATH_RE.match(item):
                raise ValueError(f"group_by entry {item!r} must be a dotted snake_case path")
        return v

    @field_validator("having")
    @classmethod
    def _having_syntax(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key, cond in v.items():
            _validate_filter_value(key, cond)
        return v

    @field_validator("where_compare")
    @classmethod
    def _where_compare_syntax(cls, v: dict[str, Any]) -> dict[str, Any]:
        for key, cond in v.items():
            if not _SINGLE_SNAKE_RE.match(key):
                raise ValueError(f"where_compare key {key!r} must be a compare output alias")
            _validate_filter_value(key, cond)
        return v

    @model_validator(mode="after")
    def _aggregate_mode(self) -> "Query":
        if self.compare is not None:
            if self.project is not None:
                raise ValueError("project is not allowed together with compare")
            if self.traverse:
                raise ValueError("traverse is not allowed together with compare")
            if self.group_by or self.aggregate or self.having or self.top_n is not None:
                raise ValueError("compare cannot be combined with group_by/aggregate/having/top_n")
            aliases = set(self.compare.output_aliases)
            for key in self.where_compare:
                if key not in aliases:
                    raise ValueError(
                        f"where_compare key {key!r} must be a compare output alias: {sorted(aliases)}"
                    )
            orderable = set(aliases) | {self.compare.entity}
            if self.compare.mode == "previous_period":
                orderable.add(self.compare.time)
            for spec in self.order_by:
                if spec.property not in orderable:
                    raise ValueError(
                        f"order_by {spec.property!r} must be a compare output alias or "
                        f"compare entity/time path: {sorted(orderable)}"
                    )
            return self
        if self.where_compare:
            raise ValueError("where_compare requires compare")
        aggregated = bool(self.group_by or self.aggregate)
        if not aggregated:
            if self.having:
                raise ValueError("having requires group_by or aggregate")
            if self.top_n is not None:
                raise ValueError("top_n requires group_by and aggregate")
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
        if self.top_n is not None:
            group_keys = {group_by_key(item) for item in self.group_by}
            for path in self.top_n.partition_by:
                if path not in group_keys:
                    raise ValueError(
                        f"top_n partition_by {path!r} must be a group_by entry: {sorted(group_keys)}"
                    )
            referable = set(aliases) | group_keys
            for spec in self.top_n.order_by:
                if spec.property not in referable:
                    raise ValueError(
                        f"top_n order_by {spec.property!r} must be a group key or "
                        f"aggregate alias: {sorted(referable)}"
                    )
        return self
