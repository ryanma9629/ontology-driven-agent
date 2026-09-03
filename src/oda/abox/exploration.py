"""Read-only T-Box and A-Box exploration through the Modeled SQL catalog.

Exploration generates fixed, bounded Modeled SQL from an immutable catalog. It
never compiles caller-provided SQL or accesses physical mappings directly.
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
_ORDERABLE_STAT_TYPES = frozenset({"string", "int", "float", "decimal", "date", "datetime", "time", "enum"})
_DISTINCT_STAT_TYPES = frozenset((*_ORDERABLE_STAT_TYPES, "boolean", "uuid"))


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
    has_joins: bool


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
            if prop is not None and prop.visibility == "public":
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
            if path.has_joins:
                return self._profile_linked_property_stats(concept, property, root, path)
            resolved = [
                (property, path.column.type, _column(path.alias, path.column.name), path.from_and_joins, path.has_joins)
            ]
        else:
            if not root.columns:
                raise OdaError("validation_error", f"object type {concept!r} has no public properties to profile")
            base = f"FROM {_identifier(root.name)} AS m0"
            resolved = [
                (column.name, column.type, _column("m0", column.name), base, False)
                for column in root.columns
            ]

        from_and_joins = resolved[0][3]
        selects = [f"{self._row_count_expression(root, resolved[0][4])} AS __rows"]
        labels: list[tuple[str, str, bool, bool, bool]] = []
        for index, (name, column_type, expression, _, _) in enumerate(resolved, start=1):
            numeric = column_type in ("int", "float", "decimal")
            orderable = column_type in _ORDERABLE_STAT_TYPES
            distinct = column_type in _DISTINCT_STAT_TYPES
            labels.append((name, column_type, numeric, orderable, distinct))
            selects.append(f"COUNT({expression}) AS __nn_{index}")
            if distinct:
                selects.append(f"COUNT(DISTINCT {expression}) AS __di_{index}")
            if numeric:
                selects.extend(
                    [
                        f"MIN({expression}) AS __min_{index}",
                        f"MAX({expression}) AS __max_{index}",
                        f"AVG({expression}) AS __avg_{index}",
                    ]
                )
            elif orderable:
                selects.extend([f"MIN({expression}) AS __min_{index}", f"MAX({expression}) AS __max_{index}"])

        rows = self._query_items(f"SELECT {', '.join(selects)} {from_and_joins}")
        row = rows[0]
        total_rows = row["__rows"]
        columns = []
        for index, (name, column_type, numeric, orderable, distinct) in enumerate(labels, start=1):
            non_null = row[f"__nn_{index}"]
            column: dict[str, Any] = {
                "property": name,
                "type": column_type,
                "rows": total_rows,
                "non_null": non_null,
                "distinct": row[f"__di_{index}"] if distinct else None,
                "null_rate": round((total_rows - non_null) / total_rows, 4) if total_rows else None,
            }
            if orderable:
                column["min"] = row[f"__min_{index}"]
                column["max"] = row[f"__max_{index}"]
            if numeric:
                column["avg"] = float(row[f"__avg_{index}"]) if row[f"__avg_{index}"] is not None else None
            columns.append(column)
        if property is not None:
            return {"concept": concept, "property": property, **columns[0]}
        return {"concept": concept, "rows": total_rows, "columns": columns}

    def _profile_linked_property_stats(
        self,
        concept: str,
        property: str,
        root: SemanticModel,
        path: _ResolvedPath,
    ) -> dict:
        """Profile a linked value while keeping completeness metrics at root grain.

        Value-domain summaries (distinct/min/max/avg) describe matched target
        values.  ``rows``, ``non_null``, and ``null_rate`` instead describe
        root Models, so a to-many Link cannot make a null rate negative.
        """
        root_from = f"FROM {_identifier(root.name)} AS m0"
        root_rows = self._query_items(f"SELECT COUNT(1) AS __rows {root_from}")[0]["__rows"]
        expression = _column(path.alias, path.column.name)
        numeric = path.column.type in ("int", "float", "decimal")
        orderable = path.column.type in _ORDERABLE_STAT_TYPES
        distinct = path.column.type in _DISTINCT_STAT_TYPES
        selects = [f"{self._row_count_expression(root, True)} AS __nn"]
        if distinct:
            selects.append(f"COUNT(DISTINCT {expression}) AS __di")
        if numeric:
            selects.extend(
                [
                    f"MIN({expression}) AS __min",
                    f"MAX({expression}) AS __max",
                    f"AVG({expression}) AS __avg",
                ]
            )
        elif orderable:
            selects.extend([f"MIN({expression}) AS __min", f"MAX({expression}) AS __max"])
        value_row = self._query_items(
            f"SELECT {', '.join(selects)} {path.from_and_joins} "
            f"WHERE {expression} IS NOT NULL"
        )[0]
        non_null = value_row["__nn"]
        column: dict[str, Any] = {
            "property": property,
            "type": path.column.type,
            "rows": root_rows,
            "non_null": non_null,
            "distinct": value_row["__di"] if distinct else None,
            "null_rate": round((root_rows - non_null) / root_rows, 4) if root_rows else None,
        }
        if orderable:
            column["min"] = value_row["__min"]
            column["max"] = value_row["__max"]
        if numeric:
            column["avg"] = float(value_row["__avg"]) if value_row["__avg"] is not None else None
        return {"concept": concept, "property": property, **column}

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
            raise OdaError(
                "validation_error",
                f"cannot enumerate values of a json property {path!r}",
                "Use inspect_abox mode stats or sample for this property.",
                {"repair_class": "json_property_values_unsupported"},
            )
        if not _VALUE_SOURCE.fullmatch(resolved.column.source):
            raise OdaError(
                "validation_error",
                f"cannot enumerate values of an expression property {path!r}",
                "Use inspect_abox mode stats or sample for this property.",
                {"repair_class": "expression_property_values_unsupported"},
            )
        expression = _column(resolved.alias, resolved.column.name)
        sql = (
            f"SELECT {expression} AS value, COUNT(1) AS count "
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
                "name": concept,
                "description": object_type.description,
                "domain": object_type.domain,
                "aliases": list(object_type.aliases),
                "properties": self._public_properties(object_type),
                "links": self._public_links(object_type),
                "query_context": self._query_context(model),
                "actions": self._public_actions(object_type),
                "incoming_links": self._incoming_links(concept),
                "row_count": self.count_concept(concept),
            }
        }

    def query_context(self, concept: str) -> dict[str, Any]:
        """Return only the T-Box-derived Modeled SQL helpers for one Model."""
        return self._query_context(self._catalog.model(concept))

    @staticmethod
    def _public_properties(object_type: Any) -> dict[str, dict[str, Any]]:
        """Serialize only agent-facing Property metadata, never authoring mappings."""
        return {
            name: {
                "type": prop.type,
                "description": prop.description,
                "capabilities": ExplorationOperations._property_capabilities(name, prop),
                **({"aliases": list(prop.aliases)} if prop.aliases else {}),
                **({"values": [value.model_dump(exclude_none=True) for value in prop.values]} if prop.values else {}),
            }
            for name, prop in object_type.properties.items()
            if prop.visibility == "public"
        }

    @staticmethod
    def _property_capabilities(name: str, prop: Any) -> dict[str, list[str]]:
        """Expose queryable behavior without revealing the property's source mapping."""
        query = ["select"]
        if prop.type != "json":
            query.extend(("filter", "group"))
        if prop.type in {"int", "float", "decimal"}:
            query.append("aggregate")

        inspect = ["sample", "stats"]
        source = prop.source or name
        if prop.type != "json" and isinstance(source, str) and _VALUE_SOURCE.fullmatch(source):
            inspect.append("values")
        return {"query": query, "inspect": inspect}

    @staticmethod
    def _public_links(object_type: Any) -> dict[str, dict[str, Any]]:
        """Expose semantic navigation contracts without Link binding metadata."""
        links: dict[str, dict[str, Any]] = {}
        for name, link in object_type.links.items():
            definition: dict[str, Any] = {
                "target": link.target,
                "description": link.description,
                **({"aliases": list(link.aliases)} if link.aliases else {}),
            }
            if link.cardinality is not None:
                definition["cardinality"] = link.cardinality
            if link.multiplicity is not None:
                definition["multiplicity"] = link.multiplicity.model_dump()
            if link.inverse is not None:
                definition["inverse"] = (
                    link.inverse if isinstance(link.inverse, str) else link.inverse.model_dump()
                )
            links[name] = definition
        return links

    @staticmethod
    def _query_alias(model_name: str) -> str:
        """Return a readable deterministic alias without using physical metadata."""
        return re.sub(r"(?<!^)(?=[A-Z])", "_", model_name).lower()

    def _query_context(self, model: SemanticModel) -> dict[str, Any]:
        """Derive caller-ready Modeled SQL Link fragments from the active T-Box."""
        root_alias = self._query_alias(model.name)

        def related_alias(model_name: str) -> str:
            alias = self._query_alias(model_name)
            return f"{alias}_related" if alias == root_alias else alias

        outgoing = []
        for navigation in sorted(
            (item for item in self._catalog.navigations if item.source_model == model.name),
            key=lambda item: (item.name, item.target_model),
        ):
            target_alias = related_alias(navigation.target_model)
            outgoing.append(
                {
                    "link": navigation.name,
                    "target": navigation.target_model,
                    "join": (
                        f"JOIN {navigation.target_model} AS {target_alias} "
                        f"ON {root_alias}.{navigation.name} = {target_alias}"
                    ),
                }
            )

        incoming = []
        for navigation in sorted(
            (item for item in self._catalog.navigations if item.target_model == model.name),
            key=lambda item: (item.source_model, item.name),
        ):
            source_alias = related_alias(navigation.source_model)
            incoming.append(
                {
                    "from": navigation.source_model,
                    "link": navigation.name,
                    "join": (
                        f"JOIN {navigation.source_model} AS {source_alias} "
                        f"ON {source_alias}.{navigation.name} = {root_alias}"
                    ),
                }
            )

        return {
            "from": f"FROM {model.name} AS {root_alias}",
            "outgoing_links": outgoing,
            "incoming_links": incoming,
        }

    @staticmethod
    def _public_actions(object_type: Any) -> dict[str, dict[str, Any]]:
        """Retain an Action's semantic contract while omitting executable effects."""
        from .actions.validation import parameter_schema
        def parameters(values: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
            return {
                name: {
                    "type": param.type,
                    "required": param.required,
                    **({"description": param.description} if param.description is not None else {}),
                    **({"values": list(param.values)} if param.values is not None else {}),
                    **{key: value for key, value in param.model_dump(mode="json").items()
                       if key in {"minimum", "maximum", "min_length", "max_length", "pattern"} and value is not None},
                }
                for name, param in values.items()
            }

        return {
            name: {
                "description": action.description,
                "aliases": list(action.aliases),
                "inputs": parameters(action.inputs),
                "outputs": parameters(action.outputs),
                "input_schema": parameter_schema(action.inputs),
                "output_schema": parameter_schema(action.outputs),
                "effect": action.effect,
                "idempotent": action.idempotent,
                "mutability": "write" if (action.sql and action.sql.write) or (action.http and action.http.write) else "read",
                "modes": ["preview", "execute", "status"],
                "preview_configured": bool(action.sql and action.sql.inspection_statement),
                "preview_semantics": "Read-only inspection; availability is reported per invocation, never simulated writes.",
            }
            for name, action in object_type.actions.items()
        }

    def _incoming_links(self, concept: str) -> list[dict]:
        incoming = []
        for navigation in self._catalog.navigations:
            if navigation.target_model != concept:
                continue
            definition = {
                "link": navigation.name,
                "from": navigation.source_model,
                "direction": "inverse" if navigation.is_inverse else "forward",
            }
            if navigation.targets_per_source is not None:
                definition["targets_per_source"] = navigation.targets_per_source
                definition["sources_per_target"] = navigation.sources_per_target
            else:
                # Versions 1–3 remain loadable through catalog normalization.
                definition["cardinality"] = navigation.cardinality
            incoming.append(definition)
        return incoming

    def count_concept(self, concept: str) -> Optional[int]:
        """Return a semantic Model row count, or ``None`` when it cannot run."""
        try:
            model = self._catalog.model(concept)
            rows = self._query_items(
                f"SELECT COUNT(1) AS count FROM {_identifier(model.name)} AS m0"
            )
            return rows[0]["count"]
        except OdaError:
            return None

    @staticmethod
    def _row_count_expression(model: SemanticModel, has_joins: bool) -> str:
        """Count root rows without relying on a nullable public projection."""
        if not has_joins:
            return "COUNT(1)"
        keys = [_column("m0", key) for key in model.key_columns]
        if len(keys) == 1:
            return f"COUNT(DISTINCT {keys[0]})"
        if not keys:
            raise OdaError("validation_error", f"Model {model.name!r} has no key suitable for linked statistics")
        return f"COUNT(DISTINCT ({', '.join(keys)}))"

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
            join_kind = "LEFT JOIN" if navigation.targets_per_source in {"zero_or_one", "zero_or_many"} else "JOIN"
            if template.kind == "direct":
                joins.append(
                    f"{join_kind} {_identifier(target.name)} AS {target_alias} ON "
                    + " AND ".join(
                        f"{_column(alias, source_key)} = {_column(target_alias, target_key)}"
                        for source_key, target_key in zip(template.source_keys, template.target_keys, strict=True)
                    )
                )
            else:
                assert template.bridge_model is not None
                bridge_alias = f"b{index}"
                joins.append(
                    f"{join_kind} {_identifier(template.bridge_model)} AS {bridge_alias} ON "
                    + " AND ".join(
                        f"{_column(alias, source_key)} = {_column(bridge_alias, bridge_key)}"
                        for source_key, bridge_key in zip(
                            template.source_keys, template.bridge_source_keys, strict=True
                        )
                    )
                )
                joins.append(
                    f"{join_kind} {_identifier(target.name)} AS {target_alias} ON "
                    + " AND ".join(
                        f"{_column(bridge_alias, bridge_key)} = {_column(target_alias, target_key)}"
                        for bridge_key, target_key in zip(
                            template.bridge_target_keys, template.target_keys, strict=True
                        )
                    )
                )
            current = target
            alias = target_alias
        try:
            column = current.column(parts[-1])
        except OdaError as error:
            if error.code != "unknown_concept":
                raise
            try:
                navigation = self._catalog.navigation(current.name, parts[-1])
            except OdaError:
                raise error
            raise OdaError(
                "unknown_concept",
                f"{concept}.{path} is a Link, not a public Property.",
                (
                    f"Use get_ontology_entity to inspect {current.name} Links, then use query_abox with "
                    f"{current.name.lower()}_alias.{navigation.name} = {navigation.target_model.lower()}_alias."
                ),
                {"repair_class": "public_property_required"},
            ) from error
        from_and_joins = " ".join([f"FROM {_identifier(self._catalog.model(concept).name)} AS m0", *joins])
        return _ResolvedPath(current, alias, column, from_and_joins, bool(joins))
