"""Read-only T-Box and A-Box exploration operations.

This module owns the tools that help an agent inspect concepts and data shape
before it forms a query.  It deliberately receives its dependencies from the
application façade and never depends on transports or the reference agent.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

import sqlalchemy as sa

from ..errors import OdaError
from ..rules.registry import walk_rule_template
from ..tbox.model import TBox
from .backends.relational.compiler import (
    _JSONPATH_RE,
    _SIMPLE_IDENT_RE,
    build_query,
    resolve_path,
)
from .backends.relational.executor import QueryExecutor
from .query.dsl import Query


def _normalize_limit(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise OdaError("validation_error", f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise OdaError("validation_error", f"{field} must be an integer") from exc
    raise OdaError("validation_error", f"{field} must be an integer")


_PROPERTY_VALUE_PATHS = {
    ("aggregate", "property"),
    ("compare", "entity"),
    ("compare", "metric"),
    ("compare", "time"),
    ("date_bucket", "property"),
    ("group_by",),
    ("order_by", "property"),
    ("project",),
    ("top_n", "order_by", "property"),
    ("traverse", "project"),
}


def _property_matches(reference: str, property: str) -> bool:
    """Match an exact Query DSL path or its final property segment."""
    return reference == property or reference.rsplit(".", 1)[-1] == property


def _rule_uses_property(template: Any, property: str) -> bool:
    """Identify property-bearing Query DSL positions by structure, not words."""
    for path, value in walk_rule_template(template):
        if not path:
            continue
        # Query filters carry property paths as mapping keys.
        if path[0] in {"where", "having", "where_compare"} and len(path) > 1:
            if _property_matches(path[1], property):
                return True
        if not isinstance(value, str):
            continue
        normalized = tuple(part for part in path if not part.isdigit())
        if any(normalized[-len(location):] == location for location in _PROPERTY_VALUE_PATHS):
            if _property_matches(value, property):
                return True
    return False


class ExplorationOperations:
    """Implementation of Oda's read-only concept and data inspection tools."""

    def __init__(
        self,
        tbox: TBox,
        engine: sa.Engine,
        executor: QueryExecutor,
        config: Any,
        emit: Callable[..., None],
    ) -> None:
        self._tbox = tbox
        self._engine = engine
        self._executor = executor
        self._config = config
        self._emit = emit

    def sample(self, concept: str, limit: Optional[int | str] = None) -> dict:
        """Return a small default-projection sample of one object type."""
        if limit is None:
            limit = self._config.service.sample_limit
        if concept not in self._tbox.object_types:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        normalized_limit = max(1, min(_normalize_limit(limit, "limit"), 20))
        compiled = build_query(self._tbox, Query(select=concept, limit=normalized_limit))
        result = self._executor.execute(compiled)
        self._emit("inspect_abox", mode="sample", concept=concept, rows=len(result.items), items=result.items)
        return {"items": result.items}

    def find_properties(self, property: str) -> dict:
        concepts = []
        for name, object_type in self._tbox.object_types.items():
            prop = object_type.properties.get(property)
            if prop is not None:
                concepts.append(
                    {
                        "concept": name,
                        "domain": object_type.domain,
                        "type": prop.type,
                        "description": prop.description,
                    }
                )
        used_by_rules = []
        for name, rule in self._tbox.rules.items():
            implementation = rule.implementation
            if implementation is None:
                continue
            templates = [implementation.query] if implementation.query is not None else []
            if implementation.workflow is not None:
                templates.extend(step.query for step in implementation.workflow.steps if step.query is not None)
            if any(_rule_uses_property(template, property) for template in templates):
                used_by_rules.append(name)
        return {"concepts": concepts, "used_by_rules": used_by_rules}

    def list_ontology_entities(self, domain: Optional[str] = None, kind: Optional[str] = None) -> dict:
        if kind not in (None, "object_type", "rule"):
            raise OdaError("validation_error", "kind must be object_type or rule")
        if kind == "rule":
            return {"concepts": []}
        concepts = []
        for name, object_type in self._tbox.object_types.items():
            if domain is not None and object_type.domain != domain:
                continue
            concepts.append(
                {
                    "name": name,
                    "kind": "object_type",
                    "domain": object_type.domain,
                    "description": object_type.description,
                }
            )
        return {"concepts": concepts}

    def profile_property_stats(self, concept: str, property: Optional[str] = None) -> dict:
        object_type = self._tbox.object_types.get(concept)
        if object_type is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        key_parts = object_type.key_parts
        if property is not None:
            if property not in object_type.properties and property not in key_parts:
                raise OdaError(
                    "unknown_concept",
                    f"property {property!r} not found on object type {concept!r}",
                )
            resolved = [(property, resolve_path(self._tbox, concept, property))]
        else:
            direct_names = list(dict.fromkeys([*object_type.properties, *key_parts]))
            resolved = [(name, resolve_path(self._tbox, concept, name)) for name in direct_names]

        selects = [sa.func.count(sa.literal_column("*")).label("__rows")]
        labels: list[tuple[str, str, bool]] = []
        for name, path in resolved:
            expr = path.expr
            numeric = path.ptype in ("int", "float", "decimal")
            labels.append((name, path.ptype, numeric))
            selects.append(sa.func.count(expr).label(f"__nn_{len(labels)}"))
            selects.append(sa.func.count(sa.distinct(expr)).label(f"__di_{len(labels)}"))
            if numeric:
                selects.extend(
                    [
                        sa.func.min(expr).label(f"__min_{len(labels)}"),
                        sa.func.max(expr).label(f"__max_{len(labels)}"),
                        sa.func.avg(expr).label(f"__avg_{len(labels)}"),
                    ]
                )
            else:
                selects.extend(
                    [
                        sa.func.min(sa.cast(expr, sa.String)).label(f"__min_{len(labels)}"),
                        sa.func.max(sa.cast(expr, sa.String)).label(f"__max_{len(labels)}"),
                    ]
                )

        base = resolved[0][1].base_table
        statement = sa.select(*selects).select_from(base)
        for target, condition in resolved[0][1].joins:
            statement = statement.join(target, condition)
        with self._engine.connect() as connection:
            row = connection.execute(statement).one()

        rows = row[0]
        columns = []
        index = 1
        for name, property_type, numeric in labels:
            non_null, distinct = row[index], row[index + 1]
            index += 2
            column: dict[str, Any] = {
                "property": name,
                "type": property_type,
                "rows": rows,
                "non_null": non_null,
                "distinct": distinct,
                "null_rate": round((rows - non_null) / rows, 4) if rows else None,
            }
            if numeric:
                column.update(
                    min=float(row[index]) if row[index] is not None else None,
                    max=float(row[index + 1]) if row[index + 1] is not None else None,
                    avg=float(row[index + 2]) if row[index + 2] is not None else None,
                )
                index += 3
            else:
                column.update(min=row[index], max=row[index + 1])
                index += 2
            columns.append(column)
        if property is not None:
            return {"concept": concept, "property": property, **columns[0]}
        return {"concept": concept, "rows": rows, "columns": columns}

    def profile_property_values(
        self, concept: str, property: Optional[str] = None, limit: Optional[int] = None
    ) -> dict:
        if limit is None:
            limit = self._config.service.profile_property_values_limit
        limit = max(1, min(_normalize_limit(limit, "limit"), 100))
        object_type = self._tbox.object_types.get(concept)
        if object_type is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        if property is not None:
            values = self._values_for_path(concept, property, limit)
            self._emit(
                "inspect_abox",
                mode="values",
                concept=concept,
                property=property,
                values_count=len(values),
                values=values,
            )
            return {"values": values}
        result: dict[str, Any] = {}
        for property_name, prop in object_type.properties.items():
            if prop.type == "json":
                continue
            source = prop.source or property_name
            if not (_SIMPLE_IDENT_RE.match(source) or _JSONPATH_RE.match(source)):
                continue
            result[property_name] = self._values_for_path(concept, property_name, limit)
        self._emit("inspect_abox", mode="values", concept=concept, property=None, values_count=len(result))
        return {"properties": result}

    def _values_for_path(self, concept: str, path: str, limit: int) -> list[dict]:
        resolved = resolve_path(self._tbox, concept, path)
        if resolved.ptype == "json":
            raise OdaError("validation_error", f"cannot enumerate values of a json property {path!r}")
        if resolved.source_form == "expression":
            raise OdaError(
                "validation_error", f"cannot enumerate values of an expression property {path!r}"
            )
        statement: sa.Select = sa.select(
            resolved.expr.label("value"), sa.func.count().label("count")
        ).select_from(resolved.base_table)
        for target, condition in resolved.joins:
            statement = statement.join(target, condition)
        statement = statement.group_by(resolved.expr).order_by(sa.func.count().desc()).limit(limit)
        with self._engine.connect() as connection:
            rows = connection.execute(statement).all()
        return [{"value": row[0], "count": row[1]} for row in rows]

    def expand(self, concept: str) -> dict:
        object_type = self._tbox.object_types.get(concept)
        if object_type is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        self._emit("get_ontology_entity", concept=concept)
        return {
            "concept": {
                **object_type.model_dump(),
                "name": concept,
                "incoming_links": self._incoming_links(concept),
                "row_count": self.count_concept(concept),
            }
        }

    def _incoming_links(self, concept: str) -> list[dict]:
        incoming = []
        for name, object_type in self._tbox.object_types.items():
            for link_name, link in object_type.links.items():
                if link.target == concept:
                    incoming.append(
                        {"link": link_name, "from": name, "cardinality": link.cardinality}
                    )
        return incoming

    def count_concept(self, name: str) -> Optional[int]:
        """Return a source-table row count, or ``None`` for uncountable sources."""
        source = self._tbox.object_types[name].source
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?", source):
            return None
        try:
            with self._engine.connect() as connection:
                return connection.execute(sa.text(f"SELECT count(*) FROM {source}")).scalar_one()
        except Exception:
            return None
