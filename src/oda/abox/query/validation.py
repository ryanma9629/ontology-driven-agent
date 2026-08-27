"""Backend-neutral semantic validation for Query DSL models."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from ...tbox.model import ObjectType, TBox
from .dsl import Query
from .errors import QueryError

_NUMERIC_TYPES = {"int", "float", "decimal"}
_RELATIONSHIP_OPS = {"$exists", "$empty"}


def _base_object_type(tbox: TBox, select: str) -> ObjectType:
    object_type = tbox.object_types.get(select)
    if object_type is None:
        raise QueryError("unknown_concept", f"unknown object type {select!r}")
    return object_type


def _follow_links(
    tbox: TBox,
    select: str,
    segments: list[str],
) -> tuple[str, ObjectType]:
    name = select
    object_type = _base_object_type(tbox, select)
    for segment in segments:
        link = object_type.links.get(segment)
        if link is None:
            raise QueryError(
                "unknown_concept",
                f"link {segment!r} not found on object type {name!r}",
            )
        name = link.target
        object_type = _base_object_type(tbox, name)
    return name, object_type


def validate_property_path(tbox: TBox, select: str, path: str) -> str:
    """Validate a scalar property/key path and return its declared type."""
    segments = path.split(".")
    name, object_type = _follow_links(tbox, select, segments[:-1])
    leaf = segments[-1]
    if leaf in object_type.links:
        raise QueryError(
            "validation_error",
            f"cannot use link {leaf!r} directly; use {path}.<property> instead",
        )
    prop = object_type.properties.get(leaf)
    if prop is not None:
        return prop.type
    if leaf in object_type.key_parts:
        key_prop = object_type.properties.get(leaf)
        return key_prop.type if key_prop is not None else "key"
    raise QueryError(
        "unknown_concept",
        f"property {leaf!r} not found on object type {name!r}",
    )


def _validate_relationship_path(tbox: TBox, select: str, path: str, op: str) -> None:
    segments = path.split(".")
    _, object_type = _follow_links(tbox, select, segments[:-1])
    if segments[-1] not in object_type.links:
        raise QueryError(
            "validation_error",
            f"filter {path!r}: {op} can only be used on a relationship link",
        )


def _values(cond: Any) -> list[tuple[str, Any]]:
    if isinstance(cond, dict):
        values: list[tuple[str, Any]] = []
        for operator, value in cond.items():
            if operator in {"$is_null", "$not_null", "$exists", "$empty"}:
                continue
            if operator in {"$in", "$not_in"}:
                values.extend((operator, item) for item in value)
            else:
                values.append((operator, value))
        return values
    if isinstance(cond, list):
        return [("$in", item) for item in cond]
    return [("$eq", cond)]


def _validate_typed_value(value: Any, property_type: str, path: str, op: str) -> None:
    if property_type in _NUMERIC_TYPES:
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise QueryError(
                "validation_error",
                f"filter {path!r}: operator {op} expects a number for {property_type!r} property",
            )
    elif property_type == "boolean" and not isinstance(value, bool):
        raise QueryError(
            "validation_error",
            f"filter {path!r}: operator {op} expects a boolean for 'boolean' property",
        )
    elif property_type == "date":
        valid = isinstance(value, date) and not isinstance(value, datetime)
        if isinstance(value, str):
            try:
                date.fromisoformat(value)
                valid = True
            except ValueError:
                pass
        if not valid:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: operator {op} expects an ISO-8601 date for 'date' property",
            )
    elif property_type == "datetime":
        parsed: datetime | None = value if isinstance(value, datetime) else None
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value)
            except ValueError:
                parsed = None
        if parsed is None or parsed.tzinfo is not None:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: operator {op} expects a timezone-free ISO-8601 datetime for 'datetime' property",
            )
    elif property_type == "time":
        parsed: time | None = value if isinstance(value, time) else None
        if isinstance(value, str):
            try:
                parsed = time.fromisoformat(value)
            except ValueError:
                parsed = None
        if parsed is None or parsed.tzinfo is not None:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: operator {op} expects a timezone-free ISO-8601 time for 'time' property",
            )


def _validate_filter(tbox: TBox, query: Query, path: str, cond: Any) -> None:
    relationship_ops = _RELATIONSHIP_OPS & set(cond) if isinstance(cond, dict) else set()
    if relationship_ops:
        if len(cond) != 1 or len(relationship_ops) != 1:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: relationship filters accept exactly one of $exists/$empty",
            )
        _validate_relationship_path(tbox, query.select, path, next(iter(relationship_ops)))
        return
    property_type = validate_property_path(tbox, query.select, path)
    _validate_condition(cond, property_type, path)


def _validate_condition(cond: Any, value_type: str, path: str) -> None:
    for operator, value in _values(cond):
        if operator == "$contains" and not isinstance(value, str):
            raise QueryError(
                "validation_error", f"filter {path!r}: $contains expects a string"
            )
        _validate_typed_value(value, value_type, path, operator)


def _aggregate_type(function: str, property_type: str | None) -> str:
    if function == "count":
        return "int"
    if function in {"sum", "avg", "median"}:
        return "decimal"
    assert property_type is not None
    return property_type


def validate_query_semantics(tbox: TBox, query: Query) -> None:
    """Validate ontology paths and type semantics without constructing SQL."""
    base = _base_object_type(tbox, query.select)

    for path, cond in query.where.items():
        _validate_filter(tbox, query, path, cond)

    if query.project is not None:
        for name in query.project:
            validate_property_path(tbox, query.select, name)

    for traverse in query.traverse:
        link = base.links.get(traverse.link)
        if link is None:
            raise QueryError(
                "unknown_concept",
                f"link {traverse.link!r} not found on object type {query.select!r}",
            )
        target = _base_object_type(tbox, link.target)
        if traverse.project is not None:
            for name in traverse.project:
                if name not in target.properties and name not in target.key_parts:
                    raise QueryError(
                        "unknown_concept",
                        f"property {name!r} not found on object type {link.target!r}",
                    )

    group_types: dict[str, str] = {}
    for item in query.group_by:
        if isinstance(item, str):
            group_types[item] = validate_property_path(tbox, query.select, item)
        else:
            bucket = item.date_bucket
            property_type = validate_property_path(tbox, query.select, bucket.property)
            if property_type not in {"date", "datetime"}:
                raise QueryError(
                    "validation_error",
                    f"date_bucket property {bucket.property!r} must be date or datetime, got {property_type!r}",
                )
            group_types[bucket.alias] = "datetime"

    aggregate_types: dict[str, str] = {}
    for aggregate in query.aggregate:
        property_type = (
            validate_property_path(tbox, query.select, aggregate.property_)
            if aggregate.property_ is not None
            else None
        )
        if aggregate.function in {"sum", "avg", "median"} and property_type not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"aggregate {aggregate.function!r} on {aggregate.property_!r} requires a numeric type, got {property_type!r}",
            )
        aggregate_types[aggregate.effective_alias] = _aggregate_type(
            aggregate.function, property_type
        )

    if query.group_by or query.aggregate:
        orderable = {**group_types, **aggregate_types}
        for order in query.order_by:
            if order.property not in orderable:
                raise QueryError(
                    "validation_error",
                    f"order_by {order.property!r} must be a group key or aggregate "
                    f"alias ({list(orderable)!r})",
                )
        for alias, cond in query.having.items():
            value_type = aggregate_types.get(alias)
            if value_type is None:
                raise QueryError(
                    "validation_error",
                    f"having key {alias!r} must be an aggregate alias",
                )
            _validate_condition(cond, value_type, alias)

    if query.compare is not None:
        compare = query.compare
        validate_property_path(tbox, query.select, compare.entity)
        time_type = validate_property_path(tbox, query.select, compare.time)
        metric_type = validate_property_path(tbox, query.select, compare.metric)
        if time_type not in {"date", "datetime"}:
            raise QueryError(
                "validation_error",
                f"compare time {compare.time!r} must be date or datetime, got {time_type!r}",
            )
        if metric_type not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"compare metric {compare.metric!r} must be numeric, got {metric_type!r}",
            )
        if compare.mode == "between":
            _validate_typed_value(compare.from_, time_type, compare.time, "$eq")
            _validate_typed_value(compare.to, time_type, compare.time, "$eq")
        compare_types = {alias: "decimal" for alias in compare.output_aliases}
        for alias, cond in query.where_compare.items():
            _validate_condition(cond, compare_types[alias], alias)

    if not query.group_by and not query.aggregate and query.compare is None:
        for order in query.order_by:
            validate_property_path(tbox, query.select, order.property)


def query_output_paths(tbox: TBox, query: Query) -> set[str]:
    """Return the row paths emitted by a semantically valid Query."""
    base = _base_object_type(tbox, query.select)
    if query.compare is not None:
        paths = {query.compare.entity, *query.compare.output_aliases}
        if query.compare.mode == "previous_period":
            paths.add(query.compare.time)
        return paths
    if query.group_by or query.aggregate:
        paths = {
            item if isinstance(item, str) else item.date_bucket.alias
            for item in query.group_by
        }
        paths.update(aggregate.effective_alias for aggregate in query.aggregate)
        return paths

    base_paths = (
        list(query.project)
        if query.project is not None
        else [*base.key_parts, *base.properties]
    )
    paths = set(base_paths)
    for traverse in query.traverse:
        link = base.links[traverse.link]
        target = _base_object_type(tbox, link.target)
        projected = (
            list(traverse.project)
            if traverse.project is not None
            else [*target.key_parts, *target.properties]
        )
        paths.update(f"{traverse.link}.{name}" for name in projected)
    return paths


__all__ = ["query_output_paths", "validate_property_path", "validate_query_semantics"]
