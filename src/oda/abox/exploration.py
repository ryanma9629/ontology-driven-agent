"""Read-only T-Box and A-Box exploration through the Modeled SQL catalog.

Exploration generates fixed, bounded Modeled SQL from an immutable catalog. It
never compiles a caller-provided DSL or accesses physical mappings directly.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Callable, Mapping, Optional

from ..errors import OdaError
from ..tbox.model import TBox
from .modeled_sql.catalog import JoinTemplate, SemanticCatalog, SemanticColumn, SemanticModel
from .modeled_sql.execute import ExecutedModeledQuery


_VALUE_SOURCE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)*$")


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


def _identifier(name: str) -> str:
    """Quote a trusted catalog identifier for a fixed generated statement."""
    return '"' + name.replace('"', '""') + '"'


def _column(alias: str, name: str) -> str:
    return f"{alias}.{_identifier(name)}"


@dataclass(frozen=True)
class _ResolvedPath:
    model: SemanticModel
    alias: str
    column: SemanticColumn
    from_and_joins: str


class ExplorationOperations:
    """Implementation of Oda's read-only concept and data inspection tools."""

    def __init__(
        self,
        tbox: TBox,
        catalog: SemanticCatalog,
        query_modeled_sql: Callable[
            [str, Mapping[str, object]], tuple[str, str, ExecutedModeledQuery]
        ],
        config: Any,
        emit: Callable[..., None],
    ) -> None:
        self._tbox = tbox
        self._catalog = catalog
        self._query_modeled_sql = query_modeled_sql
        self._config = config
        self._emit = emit

    def _query_items(self, sql: str) -> list[dict[str, Any]]:
        _, _, result = self._query_modeled_sql(sql, {})
        return result.items

    def sample(self, concept: str, limit: Optional[int | str] = None) -> dict:
        """Return a bounded sample containing only public Model columns."""
        if limit is None:
            limit = self._config.service.sample_limit
        model = self._catalog.model(concept)
        normalized_limit = max(1, min(_normalize_limit(limit, "limit"), 20))
        if not model.columns:
            raise OdaError("validation_error", f"object type {concept!r} has no public properties to sample")
        projections = ", ".join(
            f"{_column('m0', column.name)} AS {_identifier(column.name)}" for column in model.columns
        )
        sql = f"SELECT {projections} FROM {_identifier(model.name)} AS m0 LIMIT {normalized_limit}"
        items = self._query_items(sql)
        self._emit("inspect_abox", mode="sample", concept=concept, rows=len(items), items=items)
        return {"items": items}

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
        return {"concepts": concepts}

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
        """Return aggregate statistics using public semantic columns."""
        root = self._catalog.model(concept)
        if property is not None:
            path = self._resolve_path(concept, property)
            resolved = [(property, path.column.type, _column(path.alias, path.column.name), path.from_and_joins)]
        else:
            if not root.columns:
                raise OdaError("validation_error", f"object type {concept!r} has no public properties to profile")
            base = f"FROM {_identifier(root.name)} AS m0"
            resolved = [
                (column.name, column.type, _column("m0", column.name), base)
                for column in root.columns
            ]

        from_and_joins = resolved[0][3]
        row_column = self._row_count_column(root)
        selects = [f"COUNT({_column('m0', row_column)}) AS __rows"]
        labels: list[tuple[str, str, bool]] = []
        for index, (name, column_type, expression, _) in enumerate(resolved, start=1):
            numeric = column_type in ("int", "float", "decimal")
            labels.append((name, column_type, numeric))
            selects.append(f"COUNT({expression}) AS __nn_{index}")
            selects.append(f"COUNT(DISTINCT {expression}) AS __di_{index}")
            if numeric:
                selects.extend(
                    [
                        f"MIN({expression}) AS __min_{index}",
                        f"MAX({expression}) AS __max_{index}",
                        f"AVG({expression}) AS __avg_{index}",
                    ]
                )
            else:
                selects.extend([f"MIN({expression}) AS __min_{index}", f"MAX({expression}) AS __max_{index}"])

        rows = self._query_items(f"SELECT {', '.join(selects)} {from_and_joins}")
        row = rows[0]
        total_rows = row["__rows"]
        columns = []
        for index, (name, column_type, numeric) in enumerate(labels, start=1):
            non_null = row[f"__nn_{index}"]
            column: dict[str, Any] = {
                "property": name,
                "type": column_type,
                "rows": total_rows,
                "non_null": non_null,
                "distinct": row[f"__di_{index}"],
                "null_rate": round((total_rows - non_null) / total_rows, 4) if total_rows else None,
                "min": row[f"__min_{index}"],
                "max": row[f"__max_{index}"],
            }
            if numeric:
                column["avg"] = float(row[f"__avg_{index}"]) if row[f"__avg_{index}"] is not None else None
            columns.append(column)
        if property is not None:
            return {"concept": concept, "property": property, **columns[0]}
        return {"concept": concept, "rows": total_rows, "columns": columns}

    def profile_property_values(
        self, concept: str, property: Optional[str] = None, limit: Optional[int] = None
    ) -> dict:
        if limit is None:
            limit = self._config.service.profile_property_values_limit
        normalized_limit = max(1, min(_normalize_limit(limit, "limit"), 100))
        model = self._catalog.model(concept)
        if property is not None:
            values = self._values_for_path(concept, property, normalized_limit)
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
        for column in model.columns:
            if column.type == "json" or not _VALUE_SOURCE.fullmatch(column.source):
                continue
            result[column.name] = self._values_for_path(concept, column.name, normalized_limit)
        self._emit("inspect_abox", mode="values", concept=concept, property=None, values_count=len(result))
        return {"properties": result}

    def _values_for_path(self, concept: str, path: str, limit: int) -> list[dict]:
        resolved = self._resolve_path(concept, path)
        if resolved.column.type == "json":
            raise OdaError("validation_error", f"cannot enumerate values of a json property {path!r}")
        if not _VALUE_SOURCE.fullmatch(resolved.column.source):
            raise OdaError(
                "validation_error", f"cannot enumerate values of an expression property {path!r}"
            )
        expression = _column(resolved.alias, resolved.column.name)
        sql = (
            f"SELECT {expression} AS value, COUNT({expression}) AS count "
            f"{resolved.from_and_joins} GROUP BY {expression} ORDER BY count DESC LIMIT {limit}"
        )
        return self._query_items(sql)

    def expand(self, concept: str) -> dict:
        object_type = self._tbox.object_types.get(concept)
        if object_type is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        model = self._catalog.model(concept)
        self._emit("get_ontology_entity", concept=concept)
        return {
            "concept": {
                **object_type.model_dump(),
                "name": concept,
                "incoming_links": self._incoming_links(concept),
                "row_count": self.count_concept(concept),
                "modeled_sql": self._modeled_sql_definition(model),
            }
        }

    def _incoming_links(self, concept: str) -> list[dict]:
        return [
            {
                "link": navigation.name,
                "from": navigation.source_model,
                "cardinality": navigation.cardinality or navigation.targets_per_source,
            }
            for navigation in self._catalog.navigations
            if navigation.target_model == concept and not navigation.is_inverse
        ]

    def _modeled_sql_definition(self, model: SemanticModel) -> dict[str, Any]:
        links = {}
        for navigation in self._catalog.navigations:
            if navigation.source_model != model.name:
                continue
            template = self._catalog.join_template(model.name, navigation.name)
            links[navigation.name] = {
                "target": navigation.target_model,
                "cardinality": navigation.cardinality,
                "targets_per_source": navigation.targets_per_source,
                "sources_per_target": navigation.sources_per_target,
                "direction": "inverse" if navigation.is_inverse else "forward",
                "join": self._join_definition(template),
            }
        return {
            "model": model.name,
            "columns": [
                {
                    "name": column.name,
                    "type": column.type,
                    "description": column.description,
                    **({"enum_values": list(column.enum_values)} if column.enum_values is not None else {}),
                }
                for column in model.columns
            ],
            "parameter_types": {column.name: column.type for column in model.columns},
            "functions": {
                "aggregates": ["AVG", "COUNT", "MAX", "MIN", "SUM"],
                "scalar": ["ABS", "CEIL", "COALESCE", "FLOOR", "LENGTH", "LOWER", "ROUND", "TRIM", "UPPER"],
            },
            "links": links,
        }

    @staticmethod
    def _join_definition(template: JoinTemplate) -> dict[str, Any]:
        if template.kind == "direct":
            predicates = [
                f"source.{source_key} = target.{target_key}"
                for source_key, target_key in zip(template.source_keys, template.target_keys, strict=True)
            ]
        else:
            predicates = [
                f"source.{source_key} = bridge.{bridge_key}"
                for source_key, bridge_key in zip(template.source_keys, template.bridge_source_keys, strict=True)
            ] + [
                f"bridge.{bridge_key} = target.{target_key}"
                for bridge_key, target_key in zip(template.bridge_target_keys, template.target_keys, strict=True)
            ]
        return {"kind": template.kind, "on": predicates}

    def count_concept(self, concept: str) -> Optional[int]:
        """Return a semantic Model row count, or ``None`` when it cannot run."""
        try:
            model = self._catalog.model(concept)
            row_column = self._row_count_column(model)
            rows = self._query_items(
                f"SELECT COUNT({_column('m0', row_column)}) AS count FROM {_identifier(model.name)} AS m0"
            )
            return rows[0]["count"]
        except OdaError:
            return None

    @staticmethod
    def _row_count_column(model: SemanticModel) -> str:
        public_names = {column.name for column in model.columns}
        for hidden_key in model.key_columns:
            public_key = hidden_key.removeprefix("__oda_")
            if public_key in public_names:
                return public_key
        if model.columns:
            return model.columns[0].name
        raise OdaError("validation_error", f"Model {model.name!r} has no public column suitable for counting")

    def _resolve_path(self, concept: str, path: str) -> _ResolvedPath:
        if not isinstance(path, str) or not path or any(not part for part in path.split(".")):
            raise OdaError("validation_error", "property path must be a non-empty dotted string")
        parts = path.split(".")
        current = self._catalog.model(concept)
        alias = "m0"
        joins: list[str] = []
        for index, role in enumerate(parts[:-1], start=1):
            navigation = self._catalog.navigation(current.name, role)
            template = self._catalog.join_template(current.name, role)
            target = self._catalog.model(navigation.target_model)
            target_alias = f"m{index}"
            if template.kind == "direct":
                joins.append(
                    f"JOIN {_identifier(target.name)} AS {target_alias} ON "
                    + " AND ".join(
                        f"{_column(alias, source_key)} = {_column(target_alias, target_key)}"
                        for source_key, target_key in zip(template.source_keys, template.target_keys, strict=True)
                    )
                )
            else:
                assert template.bridge_model is not None
                bridge_alias = f"b{index}"
                joins.append(
                    f"JOIN {_identifier(template.bridge_model)} AS {bridge_alias} ON "
                    + " AND ".join(
                        f"{_column(alias, source_key)} = {_column(bridge_alias, bridge_key)}"
                        for source_key, bridge_key in zip(
                            template.source_keys, template.bridge_source_keys, strict=True
                        )
                    )
                )
                joins.append(
                    f"JOIN {_identifier(target.name)} AS {target_alias} ON "
                    + " AND ".join(
                        f"{_column(bridge_alias, bridge_key)} = {_column(target_alias, target_key)}"
                        for bridge_key, target_key in zip(
                            template.bridge_target_keys, template.target_keys, strict=True
                        )
                    )
                )
            current = target
            alias = target_alias
        column = current.column(parts[-1])
        from_and_joins = " ".join([f"FROM {_identifier(self._catalog.model(concept).name)} AS m0", *joins])
        return _ResolvedPath(current, alias, column, from_and_joins)
