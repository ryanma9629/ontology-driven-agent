"""Semantic validation for snapshot-pinned Modeled SQL read queries."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Mapping
from uuid import UUID

import sqlglot
from pydantic import JsonValue, TypeAdapter, ValidationError
from sqlglot import exp

from ...errors import OdaError
from ...runtime.config import QueryConfig
from .catalog import JoinTemplate, Navigation, SemanticCatalog, SemanticModel
from .grain import (
    GrainProjection,
    RootGroupProof,
    derive_root_group_proofs,
    is_duplicate_insensitive_extrema,
    key_is_bound_to_single_values,
    root_group_proof_covers,
)
from .profile import validate_read_profile


@dataclass(frozen=True)
class ValidatedJoin:
    """A JOIN proved to implement one exact catalog Navigation."""

    scope_id: str
    source_alias: str
    target_alias: str
    source_relation_id: str
    target_relation_id: str
    predicate_relation_ids: tuple[str, ...]
    join_kind: str
    template: JoinTemplate
    navigation: Navigation
    semantic_link: bool = False
    sql_target_alias: str | None = None


@dataclass(frozen=True)
class _DerivedJoin:
    """A typed analytical join whose multiplicity cannot be inferred from the T-Box."""

    source_relation_id: str
    target_relation_id: str


@dataclass(frozen=True)
class ValidatedModeledQuery:
    """A query proven to stay inside one catalog-pinned read profile."""

    ast: exp.Expression
    snapshot_hash: str
    output_labels: tuple[str, ...]
    output_types: dict[str, str]
    parameter_types: dict[str, str]
    bound_parameters: dict[str, object]
    outer_limit: int | None
    max_rows: int
    model_aliases: dict[str, str]
    validated_joins: tuple[ValidatedJoin, ...]
    allows_internal_exploration_keys: bool = False


@dataclass(frozen=True)
class _Relation:
    columns: dict[str, str]
    model: SemanticModel | None = None
    enum_values: dict[str, tuple[str, ...]] = field(default_factory=dict)
    output_label_keys: frozenset[str] = frozenset()
    hidden: dict[str, str] = field(default_factory=dict)
    bridge_template: JoinTemplate | None = None
    fanout_columns: frozenset[str] = frozenset()
    root_group_proofs: tuple[RootGroupProof, ...] = ()


@dataclass(frozen=True)
class _ScopedRelation:
    """A relation instance that stays unique when an alias is reused."""

    scope_number: int
    alias: str
    relation: _Relation

    @property
    def scope_id(self) -> str:
        return f"scope_{self.scope_number}"

    @property
    def relation_id(self) -> str:
        return f"{self.scope_id}.{self.alias}"


@dataclass(frozen=True)
class _PendingThroughJoin:
    """The first, source-to-bridge hop of one generated through Navigation."""

    source: _ScopedRelation
    bridge: _ScopedRelation
    join_kind: str
    template: JoinTemplate
    navigation: Navigation


@dataclass
class _Scope:
    """Lexical relation visibility for one SELECT or UNION branch."""

    scope_number: int
    outer_aliases: Mapping[str, _ScopedRelation]
    local_aliases: dict[str, _ScopedRelation] = field(default_factory=dict)

    @property
    def scope_id(self) -> str:
        return f"scope_{self.scope_number}"

    def visible_aliases(self) -> dict[str, _ScopedRelation]:
        # Local aliases shadow aliases from an enclosing correlated query.
        return {**self.outer_aliases, **self.local_aliases}

    def relation(self, alias: str) -> _ScopedRelation | None:
        return self.local_aliases.get(alias) or self.outer_aliases.get(alias)


@dataclass
class _ValidationState:
    """Query-global output; source resolution remains local to ``_Scope``."""

    next_scope_number: int = 0
    processed_relations: dict[int, _Relation] = field(default_factory=dict)
    parameter_types: dict[str, str] = field(default_factory=dict)
    parameter_enum_values: dict[str, tuple[str, ...]] = field(default_factory=dict)
    model_aliases: dict[str, str] = field(default_factory=dict)
    joins: list[ValidatedJoin] = field(default_factory=list)
    allows_internal_exploration_keys: bool = False

    def new_scope(self, outer_aliases: Mapping[str, _ScopedRelation]) -> _Scope:
        scope = _Scope(self.next_scope_number, outer_aliases)
        self.next_scope_number += 1
        return scope


_TYPE_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    "bool": TypeAdapter(bool),
    "boolean": TypeAdapter(bool),
    "date": TypeAdapter(date),
    "datetime": TypeAdapter(datetime),
    "decimal": TypeAdapter(Decimal),
    "float": TypeAdapter(float),
    "int": TypeAdapter(int),
    "integer": TypeAdapter(int),
    "str": TypeAdapter(str),
    "string": TypeAdapter(str),
    "time": TypeAdapter(time),
    "uuid": TypeAdapter(UUID),
    "enum": TypeAdapter(str),
    "json": TypeAdapter(JsonValue),
}

_NAMED_PARAMETER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_ROW_REFERENCE_PREFIX = "__oda_ref_"
_NUMERIC_TYPES = frozenset({"int", "float", "decimal"})
_STRING_TYPES = frozenset({"string", "enum"})
_ORDERABLE_TYPES = frozenset({"int", "float", "decimal", "string", "enum", "date", "datetime", "time", "uuid"})
_EXTRACT_FIELDS_BY_TEMPORAL_TYPE = {
    "date": frozenset({"YEAR", "MONTH", "DAY"}),
    "time": frozenset({"HOUR", "MINUTE", "SECOND"}),
    "datetime": frozenset({"YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"}),
}
_CAST_TYPES = {
    "BOOLEAN": "bool",
    "SMALLINT": "int",
    "INTEGER": "int",
    "BIGINT": "int",
    "DECIMAL": "decimal",
    "NUMERIC": "decimal",
    "REAL": "float",
    "DOUBLE": "float",
    "FLOAT": "float",
    "CHAR": "string",
    "VARCHAR": "string",
    "DATE": "date",
    "TIME": "time",
    "TIMESTAMP": "datetime",
}
_AGGREGATE_CLAUSES = frozenset({"SELECT", "HAVING", "ORDER BY"})
_WINDOW_CLAUSES = frozenset({"SELECT", "ORDER BY"})
_WINDOW_ONLY_FUNCTIONS = (
    exp.DenseRank,
    exp.FirstValue,
    exp.Lag,
    exp.LastValue,
    exp.Lead,
    exp.Rank,
    exp.RowNumber,
)
_CAST_TARGETS_BY_SOURCE = {
    "bool": frozenset({"bool", "string"}),
    "int": frozenset({"int", "float", "decimal", "string"}),
    "float": frozenset({"int", "float", "decimal", "string"}),
    "decimal": frozenset({"int", "float", "decimal", "string"}),
    "string": frozenset(
        {"bool", "int", "float", "decimal", "string", "date", "time", "datetime", "uuid"}
    ),
    "enum": frozenset({"string"}),
    "date": frozenset({"date", "datetime", "string"}),
    "time": frozenset({"time", "string"}),
    "datetime": frozenset({"date", "time", "datetime", "string"}),
    "uuid": frozenset({"uuid", "string"}),
}


@dataclass(frozen=True)
class _FunctionSignature:
    """One portable function's complete SQLGlot argument surface.

    SQLGlot distributes function arguments between ``this``, ``expressions``,
    and function-specific fields.  Keeping those fields in one explicit table
    prevents a new or overlooked field from silently widening Modeled SQL.
    """

    name: str
    argument_fields: tuple[str, ...]
    min_arguments: int
    max_arguments: int | None
    allowed_metadata: Mapping[str, frozenset[object]] = field(default_factory=dict)


_FUNCTION_SIGNATURES: dict[type[exp.Expression], _FunctionSignature] = {
    exp.Abs: _FunctionSignature("ABS", ("this",), 1, 1),
    exp.Avg: _FunctionSignature("AVG", ("this", "expressions"), 1, 1),
    exp.Ceil: _FunctionSignature("CEIL", ("this",), 1, 1),
    exp.Coalesce: _FunctionSignature("COALESCE", ("this", "expressions"), 2, None),
    exp.Concat: _FunctionSignature(
        "CONCAT",
        ("this", "expressions"),
        2,
        None,
        {"safe": frozenset({True}), "coalesce": frozenset({False, None})},
    ),
    exp.Count: _FunctionSignature(
        "COUNT",
        ("this", "expressions"),
        1,
        1,
        {"big_int": frozenset({True, False, None})},
    ),
    exp.DenseRank: _FunctionSignature("DENSE_RANK", ("this", "expressions"), 0, 0),
    exp.FirstValue: _FunctionSignature("FIRST_VALUE", ("this",), 1, 1),
    exp.Floor: _FunctionSignature("FLOOR", ("this",), 1, 1),
    exp.Lag: _FunctionSignature("LAG", ("this", "offset", "default"), 1, 3),
    exp.LastValue: _FunctionSignature("LAST_VALUE", ("this",), 1, 1),
    exp.Lead: _FunctionSignature("LEAD", ("this", "offset", "default"), 1, 3),
    exp.Length: _FunctionSignature("LENGTH", ("this",), 1, 1),
    exp.Lower: _FunctionSignature("LOWER", ("this",), 1, 1),
    exp.Max: _FunctionSignature("MAX", ("this", "expressions"), 1, 1),
    exp.Min: _FunctionSignature("MIN", ("this", "expressions"), 1, 1),
    exp.Nullif: _FunctionSignature("NULLIF", ("this", "expression"), 2, 2),
    exp.Rank: _FunctionSignature("RANK", ("this", "expressions"), 0, 0),
    exp.Round: _FunctionSignature("ROUND", ("this", "decimals"), 1, 2),
    exp.RowNumber: _FunctionSignature("ROW_NUMBER", ("this", "expressions"), 0, 0),
    exp.Substring: _FunctionSignature("SUBSTRING", ("this", "start", "length"), 2, 3),
    exp.Sum: _FunctionSignature("SUM", ("this", "expressions"), 1, 1),
    exp.Trim: _FunctionSignature(
        "TRIM",
        ("this", "expression"),
        1,
        2,
        {"position": frozenset({None, "LEADING", "TRAILING", "BOTH"})},
    ),
    exp.Upper: _FunctionSignature("UPPER", ("this",), 1, 1),
}


def _repair_class(message: str) -> str | None:
    """Map stable semantic violations to a bounded, non-sensitive repair code."""
    lowered = message.lower()
    if "measure after a to-many link fan-out" in lowered:
        return "fanout_aggregate_requires_preaggregation"
    if "requires a from semantic model or cte" in lowered:
        return "semantic_from_required"
    if "explicit alias for every model or cte" in lowered:
        return "relation_alias_required"
    if "explicit as alias" in lowered:
        return "projection_alias_required"
    if "missing parameter" in lowered or "unexpected parameter" in lowered:
        return "parameter_binding_required"
    if "incompatible semantic types" in lowered:
        return "semantic_type_alignment_required"
    if "group by expression" in lowered:
        return "grouping_expression_required"
    if "unknown property" in lowered or "unqualified column" in lowered:
        return "public_property_required"
    if "internal semantic key" in lowered:
        return "internal_key_restricted"
    if "model-to-derived relation" in lowered:
        return "derived_relation_only"
    if "derived relation join" in lowered:
        return "derived_relation_column_equality_required"
    if "canonical link" in lowered or "link predicate" in lowered:
        return "canonical_link_required"
    if "only inner or left relationship joins" in lowered:
        return "relationship_join_kind_required"
    return None


def _error(message: str, hint: str, *, repair_class: str | None = None) -> OdaError:
    repair_class = repair_class or _repair_class(message)
    details = {"repair_class": repair_class} if repair_class is not None else None
    return OdaError("validation_error", f"Modeled SQL {message}", hint, details)


def _authoring_diagnostics(statement: exp.Expression) -> list[dict[str, str]]:
    """Collect independent, deterministic Modeled SQL authoring corrections.

    This is intentionally narrower than semantic validation: it never guesses
    Models, Properties, joins, or types.  The normal validator still chooses
    the primary error; these items simply let an agent fix other mechanical
    authoring defects in the same parsed statement.
    """
    diagnostics: list[dict[str, str]] = []
    for table in statement.find_all(exp.Table):
        if isinstance(table.args.get("alias"), exp.TableAlias) and table.alias:
            continue
        diagnostics.append(
            {
                "repair_class": "relation_alias_required",
                "message": "Every Model or CTE requires an explicit AS alias.",
                "hint": "Give every Model and CTE an explicit AS alias.",
            }
        )
    for select in statement.find_all(exp.Select):
        for projection in select.expressions:
            has_wildcard = any(
                not isinstance(star.parent, exp.Count)
                for star in projection.find_all(exp.Star)
            )
            conventional_exists_projection = (
                _is_exists_query(select)
                and len(select.expressions) == 1
                and isinstance(projection, exp.Literal)
                and projection.is_number
            )
            if has_wildcard:
                diagnostics.append(
                    {
                        "repair_class": "wildcard_projection_unsupported",
                        "message": "SELECT * is not supported by Modeled SQL.",
                        "hint": "List each needed public Property explicitly.",
                    }
                )
            if not has_wildcard and not conventional_exists_projection and not isinstance(projection, exp.Alias):
                diagnostics.append(
                    {
                        "repair_class": "projection_alias_required",
                        "message": "Every SELECT projection requires an explicit AS alias.",
                        "hint": "Give every SELECT projection an explicit AS output_label.",
                    }
                )
    return diagnostics


def _attach_authoring_diagnostics(error: OdaError, diagnostics: list[dict[str, str]]) -> None:
    """Add batch guidance without changing a stable primary validation error."""
    if len(diagnostics) < 2:
        return
    details = dict(error.details or {})
    details["diagnostics"] = diagnostics
    error.details = details


def _identifier_key(identifier: exp.Identifier | None, value: str) -> str:
    """Normalize portable SQL identifiers while retaining quoted case."""
    if isinstance(identifier, exp.Identifier) and identifier.args.get("quoted"):
        return value
    return value.lower()


def _alias_key(alias: exp.TableAlias, value: str) -> str:
    identifier = alias.this if isinstance(alias.this, exp.Identifier) else None
    return _identifier_key(identifier, value)


def _column_table_key(column: exp.Column) -> str:
    return _identifier_key(column.args.get("table"), column.table)


def _column_name_key(column: exp.Column) -> str:
    return _identifier_key(column.this if isinstance(column.this, exp.Identifier) else None, column.name)


def _projection_label(projection: exp.Expression) -> str:
    if not isinstance(projection, exp.Alias) or not projection.alias:
        raise _error(
            "requires every projection to use an explicit AS alias.",
            "Write each projection as expression AS unique_output_label.",
            repair_class="projection_alias_required",
        )
    alias = projection.args.get("alias")
    label = _identifier_key(alias if isinstance(alias, exp.Identifier) else None, projection.alias)
    if projection.alias.casefold().startswith(_RESERVED_ROW_REFERENCE_PREFIX):
        raise _error(
            "uses the reserved __oda_ref_* projection alias namespace for internal row references.",
            "Choose an output alias outside the reserved __oda_ref_* namespace.",
        )
    return label


def _projection_label_key(projection: exp.Expression) -> str:
    assert isinstance(projection, exp.Alias)
    alias = projection.args.get("alias")
    return _identifier_key(alias if isinstance(alias, exp.Identifier) else None, projection.alias)


def _literal_integer(expression: exp.Expression | None, field_name: str) -> int | None:
    if expression is None:
        return None
    if not isinstance(expression, exp.Literal) or expression.is_string:
        raise _error(
            f"requires {field_name} to be an integer literal.",
            f"Use a non-negative integer literal for {field_name} within the configured query budget.",
        )
    try:
        value = int(expression.this)
    except (TypeError, ValueError) as exc:
        raise _error(
            f"requires {field_name} to be an integer literal.",
            f"Use a non-negative integer literal for {field_name} within the configured query budget.",
        ) from exc
    if value < 0:
        raise _error(f"requires {field_name} to be non-negative.", f"Use {field_name} >= 0.")
    return value


def _scope_budgets(statement: exp.Expression, query_config: QueryConfig) -> int | None:
    """Apply explicit LIMIT/OFFSET budgets to every query scope.

    Nested SELECTs need not add a LIMIT, but an explicit nested LIMIT must not
    exceed the row budget. OFFSET is bounded in every scope because it can
    induce an expensive scan even when the parent returns few rows.
    """
    limit = statement.args.get("limit")
    offset = statement.args.get("offset")
    scope_limit = _literal_integer(limit.expression if isinstance(limit, exp.Limit) else None, "LIMIT")
    scope_offset = _literal_integer(offset.expression if isinstance(offset, exp.Offset) else None, "OFFSET")
    if scope_limit is not None and scope_limit > query_config.max_rows:
        raise OdaError(
            "query_too_expensive",
            f"LIMIT {scope_limit} exceeds query.max_rows ({query_config.max_rows}).",
            f"Lower LIMIT to at most {query_config.max_rows} in every query scope.",
            {"budget": "max_rows"},
        )
    if scope_offset is not None and scope_offset > query_config.max_offset:
        raise OdaError(
            "query_too_expensive",
            f"OFFSET {scope_offset} exceeds query.max_offset ({query_config.max_offset}).",
            f"Lower OFFSET to at most {query_config.max_offset} in every query scope.",
            {"budget": "max_offset"},
        )
    return scope_limit


def _table_relation(table: exp.Table, ctes: Mapping[str, _Relation], catalog: SemanticCatalog) -> _Relation:
    name = table.name
    cte_key = _identifier_key(table.this if isinstance(table.this, exp.Identifier) else None, name)
    if cte_key in ctes:
        return ctes[cte_key]
    try:
        model = catalog.model(name)
    except OdaError:
        try:
            bridge = catalog.bridge_template(name)
        except OdaError as bridge_error:
            raise _error(
                f"references unknown semantic Model {name!r}.",
                "Use an exact Model name returned by T-Box recall or get_ontology_entity; never use a physical table name.",
            ) from bridge_error

        source_model = catalog.model(bridge.source_model)
        target_model = catalog.model(bridge.target_model)
        source_hidden = {column.name: column.type for column in source_model.hidden}
        target_hidden = {column.name: column.type for column in target_model.hidden}
        return _Relation(
            {},
            hidden={
                **{
                    bridge_key: source_hidden[source_key]
                    for bridge_key, source_key in zip(
                        bridge.bridge_source_keys, bridge.source_keys, strict=True
                    )
                },
                **{
                    bridge_key: target_hidden[target_key]
                    for bridge_key, target_key in zip(
                        bridge.bridge_target_keys, bridge.target_keys, strict=True
                    )
                },
            },
            bridge_template=bridge,
        )
    return _Relation(
        {column.name: column.type for column in model.columns},
        model,
        {
            column.name: column.enum_values
            for column in model.columns
            if column.enum_values is not None
        },
        hidden={column.name: column.type for column in model.hidden},
    )


def _reject_alias_column_list(alias: exp.TableAlias) -> None:
    if alias.args.get("columns"):
        raise _error(
            "does not allow alias column lists.",
            "Expose columns with explicit SELECT AS aliases instead of source or CTE alias column lists.",
        )


def _add_source(
    source: exp.Expression,
    ctes: Mapping[str, _Relation],
    catalog: SemanticCatalog,
    scope: _Scope,
    state: _ValidationState,
    query_config: QueryConfig,
) -> _ScopedRelation:
    if isinstance(source, exp.Table):
        explicit_alias = source.args.get("alias")
        if not isinstance(explicit_alias, exp.TableAlias):
            raise _error("requires an explicit alias for every Model or CTE.", "Write FROM Model AS alias.")
        _reject_alias_column_list(explicit_alias)
        alias = _alias_key(explicit_alias, source.alias)
        alias_key = alias
        relation = _table_relation(source, ctes, catalog)
    elif isinstance(source, exp.Subquery):
        explicit_alias = source.args.get("alias")
        if isinstance(explicit_alias, exp.TableAlias):
            _reject_alias_column_list(explicit_alias)
        raw_alias = source.alias
        if not raw_alias:
            raise _error("requires an alias for every subquery.", "Write FROM (SELECT ...) AS alias.")
        alias = _alias_key(explicit_alias, raw_alias) if isinstance(explicit_alias, exp.TableAlias) else raw_alias.lower()
        alias_key = alias
        inner = source.this
        if not isinstance(inner, (exp.Select, exp.Union)):
            raise _error("allows only SELECT or UNION subqueries.", "Use a read-only SELECT subquery.")
        # Derived tables are not LATERAL in this portable profile. Only scalar,
        # IN, and EXISTS subqueries receive enclosing aliases for correlation.
        relation = _validate_query(inner, dict(ctes), {}, catalog, state, query_config)
    else:
        raise _error("does not allow this FROM source.", "Use a semantic Model, CTE, or SELECT subquery with an alias.")

    if alias_key in scope.local_aliases:
        raise _error(f"reuses alias {alias!r}.", "Use a distinct alias for every source relation in this query scope.")
    scoped = _ScopedRelation(scope.scope_number, alias, relation)
    scope.local_aliases[alias_key] = scoped
    if relation.model is not None:
        state.model_aliases[scoped.relation_id] = relation.model.name
    return scoped


def _resolve_column(
    column: exp.Column,
    scope: _Scope,
    output_labels: set[str],
    allowed_internal_columns: frozenset[int] = frozenset(),
) -> str:
    if column.args.get("db") or column.args.get("catalog"):
        raise _error(
            "does not allow qualified column identifiers.",
            "Qualify Properties only with their declared Model, CTE, or subquery alias.",
        )
    alias = _column_table_key(column)
    name = _column_name_key(column)
    if not alias:
        if name in output_labels and isinstance(column.parent, exp.Ordered):
            return "unknown"
        raise _error(
            f"does not allow unqualified column {name!r}.",
            "Qualify every Property with its Model or CTE alias, for example i.invoice_id.",
        )
    scoped_relation = scope.relation(alias)
    if scoped_relation is None:
        raise _error(f"references unknown alias {alias!r}.", "Declare the Model or CTE in this query scope first.")
    if name.startswith("__oda_"):
        if id(column) in allowed_internal_columns and name in scoped_relation.relation.hidden:
            return scoped_relation.relation.hidden[name]
        raise _error(
            f"does not allow internal semantic key {alias}.{name} outside canonical Link joins.",
            "Project, filter, group, and order only public Properties; use a catalog-provided Link join template for navigation.",
        )
    try:
        return scoped_relation.relation.columns[name]
    except KeyError as exc:
        suffix = "public property" if scoped_relation.relation.model is not None else "CTE output alias"
        raise _error(
            f"references unknown property {alias}.{name}.",
            f"Use a declared {suffix} and its exact spelling.",
        ) from exc


def _column_enum_values(column: exp.Column, scope: _Scope, output_labels: set[str]) -> tuple[str, ...] | None:
    """Return trusted enum literals after normal column validation."""
    _resolve_column(column, scope, output_labels)
    if not column.table:
        return None
    scoped_relation = scope.relation(_column_table_key(column))
    assert scoped_relation is not None
    return scoped_relation.relation.enum_values.get(_column_name_key(column))


def _parameter_name(placeholder: exp.Placeholder) -> str:
    name = placeholder.this
    if not isinstance(name, str) or not _NAMED_PARAMETER.fullmatch(name):
        raise _error(
            "requires named :parameter placeholders.",
            "Use a portable named binding such as :from_date; positional '?' placeholders are not supported.",
        )
    return name


def _merge_parameter_type(
    state: _ValidationState,
    name: str,
    semantic_type: str,
    enum_values: tuple[str, ...] | None = None,
) -> None:
    if semantic_type == "unknown":
        return
    existing = state.parameter_types.get(name)
    if existing is None:
        state.parameter_types[name] = semantic_type
        if semantic_type.lower() == "enum" and enum_values is not None:
            state.parameter_enum_values[name] = enum_values
        return
    if existing != semantic_type:
        raise _error(
            f"uses parameter :{name} with incompatible semantic types {existing} and {semantic_type}.",
            "Use separate named parameters for Properties with different semantic types.",
        )
    if semantic_type.lower() == "enum" and state.parameter_enum_values.get(name) != enum_values:
        raise _error(
            f"uses parameter :{name} with incompatible enum value sets.",
            "Use separate named parameters for enum Properties with different allowed values.",
        )


def _excluded_scope_children(statement: exp.Expression) -> set[int]:
    """Return query bodies whose recursive validation is owned elsewhere."""
    excluded: set[int] = set()
    with_expression = statement.args.get("with_")
    if isinstance(with_expression, exp.With):
        excluded.add(id(with_expression))
    if isinstance(statement, exp.Select):
        from_expression = statement.args.get("from_")
        if isinstance(from_expression, exp.From) and from_expression.this is not None:
            excluded.add(id(from_expression.this))
        for join in statement.args.get("joins") or []:
            if isinstance(join, exp.Join) and join.this is not None:
                excluded.add(id(join.this))
    return excluded


def _nodes_in_scope(
    root: exp.Expression,
    node_types: type[exp.Expression] | tuple[type[exp.Expression], ...],
    excluded: set[int],
) -> list[exp.Expression]:
    """Return nodes owned by one lexical scope without descending into queries."""
    found: list[exp.Expression] = []

    def visit(node: exp.Expression) -> None:
        if node is not root and id(node) in excluded:
            return
        if node is not root and isinstance(node, (exp.Select, exp.Union)):
            return
        if isinstance(node, node_types):
            found.append(node)
        for child in node.iter_expressions():
            visit(child)

    visit(root)
    return found


def _nested_expression_queries(statement: exp.Expression, excluded: set[int]) -> list[exp.Expression]:
    """Find scalar, IN, and EXISTS child queries exactly once in AST order."""
    nested: list[exp.Expression] = []

    def visit(node: exp.Expression) -> None:
        if node is not statement and id(node) in excluded:
            return
        if node is not statement and isinstance(node, (exp.Select, exp.Union)):
            nested.append(node)
            return
        for child in node.iter_expressions():
            visit(child)

    visit(statement)
    return nested


def _is_exists_query(statement: exp.Expression) -> bool:
    """Return whether a nested query is directly owned by EXISTS/NOT EXISTS."""
    parent = statement.parent
    return isinstance(parent, exp.Exists)


def _canonical_type(semantic_type: str) -> str:
    """Normalize the T-Box's scalar spelling before applying SQL signatures."""
    return {"integer": "int", "str": "string", "boolean": "bool"}.get(semantic_type.lower(), semantic_type.lower())


def _is_numeric(semantic_type: str) -> bool:
    return _canonical_type(semantic_type) in _NUMERIC_TYPES


def _is_string(semantic_type: str) -> bool:
    return _canonical_type(semantic_type) in _STRING_TYPES


def _is_null(semantic_type: str) -> bool:
    return _canonical_type(semantic_type) == "null"


def _type_name(semantic_type: str) -> str:
    return _canonical_type(semantic_type) if semantic_type else "unknown"


def _incompatible_types(left: str, right: str, context: str) -> OdaError:
    return _error(
        f"uses incompatible semantic types {_type_name(left)} and {_type_name(right)} in {context}.",
        "Use operands with the same semantic type, numeric values, or an explicit portable CAST.",
    )


def _common_type(types: tuple[str, ...], context: str) -> str:
    """Return one portable common type without silently coercing semantic data."""
    concrete = tuple(_canonical_type(item) for item in types if not _is_null(item))
    if not concrete:
        return "null"
    if any(item == "unknown" for item in concrete):
        raise _error(
            f"cannot infer a semantic type in {context}.",
            "Use a qualified semantic Property or an explicit portable CAST.",
        )
    if all(item in _NUMERIC_TYPES for item in concrete):
        if "decimal" in concrete:
            return "decimal"
        if "float" in concrete:
            return "float"
        return "int"
    if all(item in _STRING_TYPES for item in concrete):
        return "enum" if all(item == "enum" for item in concrete) else "string"
    if len(set(concrete)) == 1:
        return concrete[0]
    raise _incompatible_types(concrete[0], concrete[1], context)


def _require_numeric(semantic_type: str, function_name: str) -> None:
    if not _is_numeric(semantic_type):
        raise _error(
            f"{function_name} requires numeric input, not {_type_name(semantic_type)}.",
            "Use an int, float, or decimal Property, or make a portable explicit CAST.",
        )


def _require_integer(semantic_type: str, function_name: str) -> None:
    if _canonical_type(semantic_type) != "int":
        raise _error(
            f"{function_name} requires integer input, not {_type_name(semantic_type)}.",
            "Use an integer literal or int Property, or make a portable explicit CAST to INTEGER.",
        )


def _require_string(semantic_type: str, function_name: str) -> None:
    if not _is_string(semantic_type):
        raise _error(
            f"{function_name} requires string input, not {_type_name(semantic_type)}.",
            "Use a string or enum Property, or make a portable explicit CAST.",
        )


def _require_boolean(semantic_type: str, context: str) -> None:
    if _canonical_type(semantic_type) != "bool":
        raise _error(
            f"{context} requires boolean input, not {_type_name(semantic_type)}.",
            "Use a comparison or boolean expression in this position.",
        )


def _require_orderable(semantic_type: str, function_name: str) -> None:
    if _canonical_type(semantic_type) not in _ORDERABLE_TYPES:
        raise _error(
            f"{function_name} requires an orderable scalar input, not {_type_name(semantic_type)}.",
            "Use a numeric, string, date/time, or uuid Property instead of JSON or boolean data.",
        )


def _cast_output_type(expression: exp.Cast) -> str:
    data_type = expression.args.get("to")
    if not isinstance(data_type, exp.DataType):
        raise _error("requires a portable CAST type.", "Use a documented portable CAST type such as DATE or DECIMAL.")
    cast_name = data_type.sql(dialect="").split("(", 1)[0].upper()
    try:
        return _CAST_TYPES[cast_name]
    except KeyError as exc:  # Profile validation normally rejects this first.
        raise _error(
            f"does not allow CAST type {cast_name!r}.",
            "Use a documented portable CAST type such as DATE or DECIMAL.",
        ) from exc


def _validate_cast_compatibility(source_type: str, target_type: str) -> None:
    """Allow only portable scalar conversions whose semantic families are known."""
    source = _canonical_type(source_type)
    target = _canonical_type(target_type)
    if source == "null":
        return
    allowed_targets = _CAST_TARGETS_BY_SOURCE.get(source)
    if allowed_targets is None or target not in allowed_targets:
        raise _error(
            f"does not allow CAST from {_type_name(source)} to {_type_name(target)}.",
            "Use a documented portable CAST between compatible scalar families; temporal values cannot be cast to numeric values.",
        )


def _enum_values_for_expression(expression: exp.Expression, scope: _Scope, output_labels: set[str]) -> tuple[str, ...] | None:
    if isinstance(expression, exp.Column):
        return _column_enum_values(expression, scope, output_labels)
    if isinstance(expression, (exp.Alias, exp.Paren, exp.Bracket)):
        return _enum_values_for_expression(expression.this, scope, output_labels)
    return None


def _constrain_placeholder(
    placeholder: exp.Placeholder,
    expected_type: str | None,
    expected_expression: exp.Expression | None,
    scope: _Scope,
    output_labels: set[str],
    state: _ValidationState,
) -> str:
    if expected_type is None or _is_null(expected_type) or _canonical_type(expected_type) == "unknown":
        raise _error(
            f"cannot infer a semantic type for parameter :{_parameter_name(placeholder)}.",
            "Compare each named parameter with a typed qualified Property or explicitly CAST it.",
        )
    _merge_parameter_type(
        state,
        _parameter_name(placeholder),
        _canonical_type(expected_type),
        _enum_values_for_expression(expected_expression, scope, output_labels) if expected_expression is not None else None,
    )
    return _canonical_type(expected_type)


def _binary_expression_types(
    left: exp.Expression,
    right: exp.Expression,
    scope: _Scope,
    output_labels: set[str],
    state: _ValidationState,
    allowed_internal_columns: frozenset[int],
) -> tuple[str, str]:
    """Infer either operand first so a named parameter never becomes untyped."""
    if isinstance(left, exp.Placeholder) and not isinstance(right, exp.Placeholder):
        right_type = _expression_type(right, scope, output_labels, state, allowed_internal_columns)
        left_type = _expression_type(left, scope, output_labels, state, allowed_internal_columns, right_type, right)
        return left_type, right_type
    left_type = _expression_type(left, scope, output_labels, state, allowed_internal_columns)
    right_type = _expression_type(right, scope, output_labels, state, allowed_internal_columns, left_type, left)
    return left_type, right_type


def _ensure_compatible(left: str, right: str, context: str) -> str:
    return _common_type((left, right), context)


def _function_field_expressions(value: object) -> tuple[exp.Expression, ...]:
    """Return every expression stored in one SQLGlot function argument field."""
    if isinstance(value, exp.Expression):
        return (value,)
    if isinstance(value, (list, tuple)):
        return tuple(item for item in value if isinstance(item, exp.Expression))
    return ()


def _function_field_is_present(value: object) -> bool:
    """Treat SQLGlot's unset scalar/list defaults as absent, everything else as input."""
    if value is None or value is False:
        return False
    if isinstance(value, (list, tuple)):
        return bool(value)
    return True


def _function_signature(expression: exp.Expression) -> _FunctionSignature | None:
    return _FUNCTION_SIGNATURES.get(type(expression))


def _function_arguments(expression: exp.Expression) -> tuple[exp.Expression, ...]:
    """Return the declared positional arguments for one allowlisted function."""
    signature = _function_signature(expression)
    fields = signature.argument_fields if signature is not None else ("this", "expressions")
    return tuple(
        argument
        for field_name in fields
        for argument in _function_field_expressions(expression.args.get(field_name))
    )


def _function_arity_error(signature: _FunctionSignature) -> OdaError:
    words = {0: "zero", 1: "one", 2: "two", 3: "three"}

    def count_name(value: int) -> str:
        return words.get(value, str(value))

    if signature.min_arguments == signature.max_arguments:
        qualifier = count_name(signature.min_arguments)
        return _error(
            f"{signature.name} requires exactly {qualifier} argument{'s' if signature.min_arguments != 1 else ''}.",
            "Use the documented portable function signature without dialect-specific arguments.",
        )
    if signature.max_arguments is None:
        return _error(
            f"{signature.name} requires at least {count_name(signature.min_arguments)} arguments.",
            "Use the documented portable function signature.",
        )
    return _error(
        f"{signature.name} requires {count_name(signature.min_arguments)} or {count_name(signature.max_arguments)} arguments.",
        "Use the documented portable function signature without dialect-specific arguments.",
    )


def _validate_function_signature(expression: exp.Expression) -> None:
    """Fail closed over every populated SQLGlot field for an allowlisted function."""
    signature = _function_signature(expression)
    if signature is None:
        return

    allowed_fields = set(signature.argument_fields) | set(signature.allowed_metadata)
    unexpected = [
        field_name
        for field_name, value in expression.args.items()
        if field_name not in allowed_fields and _function_field_is_present(value)
    ]
    for field_name, allowed_values in signature.allowed_metadata.items():
        value = expression.args.get(field_name)
        if value not in allowed_values:
            unexpected.append(field_name)

    arguments = _function_arguments(expression)
    if (
        unexpected
        or len(arguments) < signature.min_arguments
        or (signature.max_arguments is not None and len(arguments) > signature.max_arguments)
    ):
        raise _function_arity_error(signature)


def _aggregate_arguments(expression: exp.AggFunc) -> tuple[exp.Expression, ...]:
    arguments = _function_arguments(expression)
    if len(arguments) == 1 and isinstance(arguments[0], exp.Distinct):
        return tuple(item for item in arguments[0].expressions if isinstance(item, exp.Expression))
    return arguments


def _is_owned_by_window(expression: exp.Expression) -> bool:
    """Return whether a function is the direct payload of one OVER clause."""
    return isinstance(expression.parent, exp.Window) and expression.parent.this is expression


def _is_inside_window(expression: exp.Expression) -> bool:
    parent = expression.parent
    while parent is not None and not isinstance(parent, (exp.Select, exp.Union)):
        if isinstance(parent, exp.Window):
            return True
        parent = parent.parent
    return False


def _validate_no_nested_analytic_expressions(expression: exp.Expression) -> None:
    """Keep aggregate and window evaluation to one level in the portable profile."""
    analytic_nodes = _nodes_in_scope(
        expression,
        (exp.AggFunc, exp.Window, _WINDOW_ONLY_FUNCTIONS),
        set(),
    )
    allowed_window_payload = expression.this if isinstance(expression, exp.Window) else None
    if any(node is not expression and node is not allowed_window_payload for node in analytic_nodes):
        raise _error(
            "does not allow nested aggregate functions or window expressions.",
            "Evaluate one aggregate or window function per expression level, using a CTE for a second stage.",
        )


def _validate_clause_expression_context(expression: exp.Expression, clause: str) -> None:
    """Apply portable aggregate/window placement before type-checking an expression."""
    analytic_nodes = _nodes_in_scope(
        expression,
        (exp.AggFunc, exp.Window, _WINDOW_ONLY_FUNCTIONS),
        set(),
    )
    window_nodes = tuple(node for node in analytic_nodes if isinstance(node, exp.Window))
    if window_nodes and clause not in _WINDOW_CLAUSES:
        raise _error(
            f"does not allow window expressions in {clause}.",
            "Use window expressions only in SELECT projections or ORDER BY; use a CTE before filtering, grouping, or HAVING.",
        )
    for function in analytic_nodes:
        if isinstance(function, _WINDOW_ONLY_FUNCTIONS) and not _is_owned_by_window(function):
            raise _error(
                f"{function.sql_name().upper()} requires an OVER clause.",
                "Add an explicit OVER (...) clause to this window-only function.",
            )
    for aggregate in analytic_nodes:
        if not isinstance(aggregate, exp.AggFunc) or _is_inside_window(aggregate):
            continue
        if clause not in _AGGREGATE_CLAUSES:
            raise _error(
                f"does not allow aggregate functions in {clause}.",
                "Use aggregates only in SELECT projections, HAVING, or ORDER BY; aggregate in a CTE before filtering or joining.",
            )
    for window in window_nodes:
        if not isinstance(window.this, (exp.AggFunc, _WINDOW_ONLY_FUNCTIONS)):
            raise _error(
                "requires OVER to apply to a documented aggregate or window function.",
                "Use OVER (...) with an allowed aggregate, ranking, offset, or value window function.",
            )
        _validate_no_nested_analytic_expressions(window)
    for aggregate in analytic_nodes:
        if isinstance(aggregate, exp.AggFunc):
            _validate_no_nested_analytic_expressions(aggregate)


def _relation_output_type(expression: exp.Expression, state: _ValidationState, context: str) -> str:
    query = expression.this if isinstance(expression, exp.Subquery) else expression
    relation = state.processed_relations.get(id(query))
    if relation is None or len(relation.columns) != 1:
        raise _error(
            f"requires {context} to project exactly one typed column.",
            "Project one explicit typed AS alias from the nested SELECT or UNION.",
        )
    return next(iter(relation.columns.values()))


def _expression_type(
    expression: exp.Expression,
    scope: _Scope,
    output_labels: set[str],
    state: _ValidationState,
    allowed_internal_columns: frozenset[int] = frozenset(),
    expected_type: str | None = None,
    expected_expression: exp.Expression | None = None,
) -> str:
    """Validate one expression recursively and return its catalog-derived type.

    The profile owns all coercion policy.  Only numeric widening and the
    string/enum family are implicit; every other conversion needs CAST.
    """
    if isinstance(expression, exp.Alias):
        return _expression_type(
            expression.this,
            scope,
            output_labels,
            state,
            allowed_internal_columns,
            expected_type,
            expected_expression,
        )
    if isinstance(expression, (exp.Paren, exp.Bracket)):
        return _expression_type(
            expression.this,
            scope,
            output_labels,
            state,
            allowed_internal_columns,
            expected_type,
            expected_expression,
        )
    _validate_function_signature(expression)
    if isinstance(expression, exp.Column):
        return _canonical_type(_resolve_column(expression, scope, output_labels, allowed_internal_columns))
    if isinstance(expression, exp.Placeholder):
        return _constrain_placeholder(
            expression,
            expected_type,
            expected_expression,
            scope,
            output_labels,
            state,
        )
    if isinstance(expression, exp.Null):
        return "null"
    if isinstance(expression, exp.Literal):
        if expression.is_string:
            return "string"
        return "int" if expression.is_int else "decimal"
    if isinstance(expression, exp.Boolean):
        return "bool"
    if isinstance(expression, exp.Cast):
        target_type = _cast_output_type(expression)
        if isinstance(expression.this, exp.Placeholder):
            _expression_type(
                expression.this,
                scope,
                output_labels,
                state,
                allowed_internal_columns,
                target_type,
                expression,
            )
        else:
            source_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
            _validate_cast_compatibility(source_type, target_type)
        return target_type
    if isinstance(expression, exp.Extract):
        field = expression.this
        value = expression.expression
        if not isinstance(field, exp.Var) or not isinstance(value, exp.Expression):
            raise _error(
                "requires EXTRACT(field FROM temporal_expression).",
                "Use EXTRACT(YEAR|MONTH|DAY|HOUR|MINUTE|SECOND FROM a date, time, or timestamp expression).",
            )
        field_name = field.sql(dialect="").upper()
        allowed_fields = frozenset().union(*_EXTRACT_FIELDS_BY_TEMPORAL_TYPE.values())
        if field_name not in allowed_fields:
            raise _error(
                f"does not allow EXTRACT field {field_name!r}.",
                "Use YEAR, MONTH, DAY, HOUR, MINUTE, or SECOND in portable EXTRACT.",
            )
        value_type = _expression_type(value, scope, output_labels, state, allowed_internal_columns)
        supported_fields = _EXTRACT_FIELDS_BY_TEMPORAL_TYPE.get(value_type)
        if supported_fields is None:
            raise _error(
                f"EXTRACT requires temporal input, not {_type_name(value_type)}.",
                "Use EXTRACT only with a date, time, or timestamp semantic expression.",
            )
        if field_name not in supported_fields:
            raise _error(
                f"does not allow EXTRACT {field_name} from {value_type} input.",
                "Use date parts with DATE, time parts with TIME, or either with TIMESTAMP.",
            )
        return "int"
    if isinstance(expression, (exp.And, exp.Or)):
        left_type, right_type = _binary_expression_types(
            expression.this, expression.expression, scope, output_labels, state, allowed_internal_columns
        )
        _require_boolean(left_type, expression.sql_name().upper())
        _require_boolean(right_type, expression.sql_name().upper())
        return "bool"
    if isinstance(expression, exp.Not):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        _require_boolean(value_type, "NOT")
        return "bool"
    if isinstance(expression, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
        left_type, right_type = _binary_expression_types(
            expression.this, expression.expression, scope, output_labels, state, allowed_internal_columns
        )
        common = _ensure_compatible(left_type, right_type, "comparison")
        if isinstance(expression, (exp.GT, exp.GTE, exp.LT, exp.LTE)):
            _require_orderable(common, "comparison")
        return "bool"
    if isinstance(expression, exp.Like):
        left_type, right_type = _binary_expression_types(
            expression.this, expression.expression, scope, output_labels, state, allowed_internal_columns
        )
        if not _is_string(left_type) or not _is_string(right_type):
            raise _error(
                f"LIKE requires string input, not {_type_name(left_type)} and {_type_name(right_type)}.",
                "Use a string or enum Property and a string pattern, or explicitly CAST both operands.",
            )
        return "bool"
    if isinstance(expression, exp.Between):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        low_type = _expression_type(
            expression.args["low"], scope, output_labels, state, allowed_internal_columns, value_type, expression.this
        )
        high_type = _expression_type(
            expression.args["high"], scope, output_labels, state, allowed_internal_columns, value_type, expression.this
        )
        common = _ensure_compatible(value_type, low_type, "BETWEEN")
        common = _ensure_compatible(common, high_type, "BETWEEN")
        _require_orderable(common, "BETWEEN")
        return "bool"
    if isinstance(expression, exp.In):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        query = expression.args.get("query")
        if isinstance(query, exp.Expression):
            _ensure_compatible(value_type, _relation_output_type(query, state, "IN subquery"), "IN")
        else:
            values = tuple(item for item in expression.expressions if isinstance(item, exp.Expression))
            if not values:
                raise _error("requires IN to contain at least one value.", "Use one or more typed values or a single-column subquery.")
            for item in values:
                item_type = _expression_type(
                    item, scope, output_labels, state, allowed_internal_columns, value_type, expression.this
                )
                _ensure_compatible(value_type, item_type, "IN")
        return "bool"
    if isinstance(expression, exp.Exists):
        return "bool"
    if isinstance(expression, exp.Is):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        right = expression.expression
        if isinstance(right, exp.Null):
            return "bool"
        right_type = _expression_type(right, scope, output_labels, state, allowed_internal_columns, value_type, expression.this)
        _ensure_compatible(value_type, right_type, "IS")
        return "bool"
    if isinstance(expression, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        left_type, right_type = _binary_expression_types(
            expression.this, expression.expression, scope, output_labels, state, allowed_internal_columns
        )
        operator = expression.key.upper()
        _require_numeric(left_type, operator)
        _require_numeric(right_type, operator)
        return _common_type((left_type, right_type), operator)
    if isinstance(expression, exp.Neg):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        _require_numeric(value_type, "unary -")
        return value_type
    if isinstance(expression, exp.Concat):
        arguments = _function_arguments(expression)
        if len(arguments) < 2:
            raise _error("CONCAT requires at least two arguments.", "Pass two or more string expressions to CONCAT.")
        for argument in arguments:
            _require_string(_expression_type(argument, scope, output_labels, state, allowed_internal_columns), "CONCAT")
        return "string"
    if isinstance(expression, (exp.Upper, exp.Lower, exp.Trim)):
        arguments = _function_arguments(expression)
        _require_string(
            _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns),
            expression.sql_name().upper(),
        )
        if isinstance(expression, exp.Trim) and len(arguments) == 2:
            _require_string(
                _expression_type(arguments[1], scope, output_labels, state, allowed_internal_columns),
                "TRIM character",
            )
        return "string"
    if isinstance(expression, exp.Length):
        arguments = _function_arguments(expression)
        if len(arguments) != 1:
            raise _error("LENGTH requires exactly one argument.", "Pass one string or enum expression to LENGTH.")
        _require_string(_expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns), "LENGTH")
        return "int"
    if isinstance(expression, exp.Substring):
        arguments = _function_arguments(expression)
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        _require_string(value_type, "SUBSTRING")
        _require_integer(
            _expression_type(arguments[1], scope, output_labels, state, allowed_internal_columns),
            "SUBSTRING start",
        )
        if len(arguments) == 3:
            _require_integer(
                _expression_type(arguments[2], scope, output_labels, state, allowed_internal_columns),
                "SUBSTRING length",
            )
        return "string"
    if isinstance(expression, (exp.Abs, exp.Ceil, exp.Floor)):
        arguments = _function_arguments(expression)
        if len(arguments) != 1:
            raise _error(
                f"{expression.sql_name().upper()} requires exactly one argument.",
                "Pass one numeric expression to this function.",
            )
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        _require_numeric(value_type, expression.sql_name().upper())
        return value_type
    if isinstance(expression, exp.Round):
        arguments = _function_arguments(expression)
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        _require_numeric(value_type, "ROUND")
        if len(arguments) == 2:
            _require_integer(
                _expression_type(arguments[1], scope, output_labels, state, allowed_internal_columns),
                "ROUND precision",
            )
        return value_type
    if isinstance(expression, exp.Coalesce):
        arguments = _function_arguments(expression)
        if len(arguments) < 2:
            raise _error("COALESCE requires at least two arguments.", "Pass two or more compatible typed expressions to COALESCE.")
        types: list[str] = []
        deferred: list[exp.Placeholder] = []
        for argument in arguments:
            if isinstance(argument, exp.Placeholder) and not types:
                deferred.append(argument)
                continue
            types.append(
                _expression_type(
                    argument,
                    scope,
                    output_labels,
                    state,
                    allowed_internal_columns,
                    types[0] if types else None,
                    arguments[0] if types else None,
                )
            )
        common = _common_type(tuple(types), "COALESCE")
        for placeholder in deferred:
            types.append(
                _expression_type(placeholder, scope, output_labels, state, allowed_internal_columns, common, None)
            )
        return _common_type(tuple(types), "COALESCE")
    if isinstance(expression, exp.Nullif):
        left_type, right_type = _binary_expression_types(
            expression.this, expression.expression, scope, output_labels, state, allowed_internal_columns
        )
        return _ensure_compatible(left_type, right_type, "NULLIF")
    if isinstance(expression, exp.Case):
        branch_types: list[str] = []
        base_expression = expression.this if isinstance(expression.this, exp.Expression) else None
        base_type = (
            _expression_type(base_expression, scope, output_labels, state, allowed_internal_columns)
            if base_expression is not None
            else None
        )
        for condition in expression.args.get("ifs") or []:
            if not isinstance(condition, exp.If):
                continue
            if base_type is None:
                _require_boolean(
                    _expression_type(condition.this, scope, output_labels, state, allowed_internal_columns),
                    "CASE WHEN",
                )
            else:
                when_type = _expression_type(
                    condition.this,
                    scope,
                    output_labels,
                    state,
                    allowed_internal_columns,
                    base_type,
                    base_expression,
                )
                _ensure_compatible(base_type, when_type, "CASE")
            branch_types.append(_expression_type(condition.args["true"], scope, output_labels, state, allowed_internal_columns))
        default = expression.args.get("default")
        if isinstance(default, exp.Expression):
            branch_types.append(_expression_type(default, scope, output_labels, state, allowed_internal_columns))
        if not branch_types:
            raise _error("requires CASE to return a typed branch.", "Provide at least one WHEN ... THEN typed expression.")
        return _common_type(tuple(branch_types), "CASE")
    if isinstance(expression, exp.Window):
        value_type = _expression_type(expression.this, scope, output_labels, state, allowed_internal_columns)
        for partition in expression.args.get("partition_by") or []:
            if isinstance(partition, exp.Expression):
                _expression_type(partition, scope, output_labels, state, allowed_internal_columns)
        order = expression.args.get("order")
        if isinstance(order, exp.Order):
            for ordered in order.expressions:
                if isinstance(ordered, exp.Ordered):
                    _expression_type(ordered.this, scope, output_labels, state, allowed_internal_columns)
        return value_type
    if isinstance(expression, exp.Count):
        arguments = _aggregate_arguments(expression)
        if len(arguments) != 1:
            raise _error(
                "COUNT requires exactly one argument.",
                "Use COUNT(*), COUNT(qualified_property), or COUNT(DISTINCT qualified_property).",
            )
        if isinstance(arguments[0], exp.Star):
            return "int"
        for argument in arguments:
            if isinstance(argument, exp.Tuple) and isinstance(expression.this, exp.Distinct):
                for item in argument.expressions:
                    _expression_type(item, scope, output_labels, state, allowed_internal_columns)
                continue
            _expression_type(argument, scope, output_labels, state, allowed_internal_columns)
        return "int"
    if isinstance(expression, (exp.Sum, exp.Avg)):
        arguments = _aggregate_arguments(expression)
        if len(arguments) != 1:
            raise _error(
                f"{expression.sql_name().upper()} requires exactly one argument.",
                "Pass one numeric semantic expression to this aggregate.",
            )
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        _require_numeric(value_type, expression.sql_name().upper())
        return "decimal" if isinstance(expression, exp.Avg) else value_type
    if isinstance(expression, (exp.Min, exp.Max)):
        arguments = _aggregate_arguments(expression)
        if len(arguments) != 1:
            raise _error(
                f"{expression.sql_name().upper()} requires exactly one argument.",
                "Pass one orderable scalar semantic expression to this aggregate.",
            )
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        _require_orderable(value_type, expression.sql_name().upper())
        return value_type
    if isinstance(expression, (exp.FirstValue, exp.LastValue, exp.Lag, exp.Lead)):
        arguments = _function_arguments(expression)
        value_type = _expression_type(arguments[0], scope, output_labels, state, allowed_internal_columns)
        if isinstance(expression, (exp.Lag, exp.Lead)) and len(arguments) >= 2:
            _require_integer(
                _expression_type(arguments[1], scope, output_labels, state, allowed_internal_columns),
                "window offset",
            )
        if isinstance(expression, (exp.Lag, exp.Lead)) and len(arguments) == 3:
            _ensure_compatible(
                value_type,
                _expression_type(
                    arguments[2], scope, output_labels, state, allowed_internal_columns, value_type, arguments[0]
                ),
                expression.sql_name().upper(),
            )
        return value_type
    if isinstance(expression, (exp.RowNumber, exp.Rank, exp.DenseRank)):
        return "int"
    if isinstance(expression, exp.Subquery):
        return _relation_output_type(expression, state, "scalar subquery")
    raise _error(
        f"cannot infer a semantic type for expression {expression.sql(dialect='')!r}.",
        "Use documented typed Modeled SQL expressions and explicit portable CAST where needed.",
    )


def _is_output_alias_reference(expression: exp.Expression, output_labels: set[str]) -> bool:
    return (
        isinstance(expression, exp.Column)
        and not _column_table_key(expression)
        and _column_name_key(expression) in output_labels
    )


def _is_windowed_aggregate(aggregate: exp.AggFunc) -> bool:
    parent = aggregate.parent
    while parent is not None and not isinstance(parent, (exp.Select, exp.Union)):
        if isinstance(parent, exp.Window):
            return True
        parent = parent.parent
    return False


def _has_nonwindowed_aggregate(expression: exp.Expression, excluded: set[int]) -> bool:
    return any(
        not _is_windowed_aggregate(aggregate)
        for aggregate in _nodes_in_scope(expression, exp.AggFunc, excluded)
    )


def _nonaggregate_columns(expression: exp.Expression) -> tuple[exp.Column, ...]:
    """Collect columns whose value remains visible after aggregate reduction."""
    columns: list[exp.Column] = []

    def visit(node: exp.Expression) -> None:
        if node is not expression and isinstance(node, (exp.Select, exp.Union)):
            return
        if isinstance(node, exp.AggFunc) and not _is_windowed_aggregate(node):
            return
        if isinstance(node, exp.Column):
            columns.append(node)
            return
        for child in node.iter_expressions():
            visit(child)

    visit(expression)
    return tuple(columns)


def _column_identity(column: exp.Column) -> tuple[str, str] | None:
    alias = _column_table_key(column)
    if not alias:
        return None
    return alias, _column_name_key(column)


def _expression_key(expression: exp.Expression) -> str:
    """Normalize unquoted identifiers so GROUP BY follows SQL identifier rules."""
    normalized = expression.copy()
    for identifier in normalized.find_all(exp.Identifier):
        if not identifier.args.get("quoted"):
            identifier.set("this", identifier.this.lower())
    return normalized.sql(dialect="")


def _validate_grouped_expression(
    expression: exp.Expression,
    group_expression_keys: frozenset[str],
    direct_group_columns: frozenset[tuple[str, str]],
    context: str,
) -> None:
    columns = _nonaggregate_columns(expression)
    if not columns:
        return
    if _expression_key(expression) in group_expression_keys:
        return
    identities = {_column_identity(column) for column in columns}
    if None not in identities and identities <= direct_group_columns:
        return
    raise _error(
        f"requires {context} to use a GROUP BY expression or only direct GROUP BY columns.",
        "Add each non-aggregate projection expression to GROUP BY, or group by its direct qualified Properties.",
    )


def _validate_grouping(statement: exp.Select, output_labels: set[str], excluded: set[int]) -> None:
    """Enforce portable aggregate/project/order grouping rather than deferring to PostgreSQL."""
    group = statement.args.get("group")
    group_expressions = tuple(group.expressions) if isinstance(group, exp.Group) else ()
    for expression in group_expressions:
        if _has_nonwindowed_aggregate(expression, set()):
            raise _error("does not allow aggregate expressions in GROUP BY.", "Group by a qualified dimension expression, never an aggregate.")

    aggregate_present = _has_nonwindowed_aggregate(statement, excluded)
    if not aggregate_present and not group_expressions:
        return
    group_expression_keys = frozenset(_expression_key(expression) for expression in group_expressions)
    direct_group_columns = frozenset(
        identity
        for expression in group_expressions
        if isinstance(expression, exp.Column)
        if (identity := _column_identity(expression)) is not None
    )

    expressions: list[tuple[exp.Expression, str]] = [
        (projection.this, "projection")
        for projection in statement.expressions
        if isinstance(projection, exp.Alias)
    ]
    having = statement.args.get("having")
    if isinstance(having, exp.Having) and isinstance(having.this, exp.Expression):
        expressions.append((having.this, "HAVING"))
    order = statement.args.get("order")
    if isinstance(order, exp.Order):
        for ordered in order.expressions:
            if isinstance(ordered, exp.Ordered) and not _is_output_alias_reference(ordered.this, output_labels):
                expressions.append((ordered.this, "ORDER BY"))

    for expression, context in expressions:
        if not group_expressions and _nonaggregate_columns(expression):
            raise _error(
                f"requires GROUP BY for non-aggregate {context} expressions when an aggregate is present.",
                "Add the qualified non-aggregate expression to GROUP BY, or remove it from the aggregate query.",
            )
        if group_expressions:
            _validate_grouped_expression(expression, group_expression_keys, direct_group_columns, context)


def _validate_select_expression_semantics(
    statement: exp.Select,
    scope: _Scope,
    output_labels: set[str],
    state: _ValidationState,
    allowed_internal_columns: frozenset[int],
) -> tuple[str, ...]:
    """Type-check every expression owned by one SELECT after nested scopes exist."""
    projection_types: list[str] = []
    for projection in statement.expressions:
        if not isinstance(projection, exp.Alias):
            continue
        _validate_clause_expression_context(projection.this, "SELECT")
        projection_types.append(_expression_type(projection.this, scope, output_labels, state, allowed_internal_columns))
    for join in statement.args.get("joins") or []:
        if isinstance(join, exp.Join) and isinstance(join.args.get("on"), exp.Expression):
            _expression_type(join.args["on"], scope, output_labels, state, allowed_internal_columns)
    where = statement.args.get("where")
    if isinstance(where, exp.Where) and isinstance(where.this, exp.Expression):
        _validate_clause_expression_context(where.this, "WHERE")
        _require_boolean(_expression_type(where.this, scope, output_labels, state, allowed_internal_columns), "WHERE")
    group = statement.args.get("group")
    if isinstance(group, exp.Group):
        for expression in group.expressions:
            _validate_clause_expression_context(expression, "GROUP BY")
            _expression_type(expression, scope, output_labels, state, allowed_internal_columns)
    having = statement.args.get("having")
    if isinstance(having, exp.Having) and isinstance(having.this, exp.Expression):
        _validate_clause_expression_context(having.this, "HAVING")
        has_group = isinstance(group, exp.Group) and bool(group.expressions)
        if not has_group and not _has_nonwindowed_aggregate(statement, _excluded_scope_children(statement)):
            raise _error(
                "HAVING requires GROUP BY or an aggregate expression.",
                "Add GROUP BY, use an aggregate predicate, or move row-level filters into WHERE.",
            )
        _require_boolean(_expression_type(having.this, scope, output_labels, state, allowed_internal_columns), "HAVING")
    order = statement.args.get("order")
    if isinstance(order, exp.Order):
        for ordered in order.expressions:
            if isinstance(ordered, exp.Ordered) and not _is_output_alias_reference(ordered.this, output_labels):
                _validate_clause_expression_context(ordered.this, "ORDER BY")
                _expression_type(ordered.this, scope, output_labels, state, allowed_internal_columns)
    return tuple(projection_types)


def _and_terms(expression: exp.Expression) -> tuple[exp.Expression, ...]:
    """Return the exact conjunction terms without accepting another Boolean form."""
    if isinstance(expression, exp.Paren):
        return _and_terms(expression.this)
    if isinstance(expression, exp.And):
        return (*_and_terms(expression.this), *_and_terms(expression.expression))
    return (expression,)


def _term_aliases(term: exp.Expression) -> frozenset[str]:
    return frozenset(
        _column_table_key(column)
        for column in _nodes_in_scope(term, exp.Column, set())
        if _column_table_key(column)
    )


def _spans_relations(term: exp.Expression, left: _ScopedRelation, right: _ScopedRelation) -> bool:
    aliases = _term_aliases(term)
    return left.alias in aliases and right.alias in aliases


def _has_noncanonical_cross_scope_term(
    terms: tuple[exp.Expression, ...],
    outer_aliases: frozenset[str],
    local_aliases: frozenset[str],
    allowed_columns: frozenset[int],
) -> bool:
    """Return whether an EXISTS WHERE term crosses scopes beyond its Link keys."""
    for term in terms:
        aliases = _term_aliases(term)
        if not (aliases & outer_aliases and aliases & local_aliases):
            continue
        if (
            isinstance(term, exp.EQ)
            and isinstance(term.this, exp.Column)
            and isinstance(term.expression, exp.Column)
            and id(term.this) in allowed_columns
            and id(term.expression) in allowed_columns
        ):
            continue
        return True
    return False


def _template_pairs(
    terms: tuple[exp.Expression, ...],
    left_relation: _ScopedRelation,
    right_relation: _ScopedRelation,
    left_keys: tuple[str, ...],
    right_keys: tuple[str, ...],
    *,
    allow_non_key_terms: bool,
) -> frozenset[int] | None:
    """Match one complete equality set, accepting only operand reversal."""
    expected = set(zip(left_keys, right_keys, strict=True))
    matched: set[tuple[str, str]] = set()
    allowed: set[int] = set()
    key_term_count = 0

    for term in terms:
        if not isinstance(term, exp.EQ) or not isinstance(term.this, exp.Column) or not isinstance(term.expression, exp.Column):
            if allow_non_key_terms and not _spans_relations(term, left_relation, right_relation):
                continue
            return None
        left, right = term.this, term.expression
        left_alias, right_alias = _column_table_key(left), _column_table_key(right)
        left_name, right_name = _column_name_key(left), _column_name_key(right)
        if left_name.startswith("__oda_") or right_name.startswith("__oda_"):
            key_term_count += 1
            if left_alias == left_relation.alias and right_alias == right_relation.alias:
                pair = (left_name, right_name)
            elif right_alias == left_relation.alias and left_alias == right_relation.alias:
                pair = (right_name, left_name)
            else:
                return None
            if pair not in expected or pair in matched:
                return None
            matched.add(pair)
            allowed.update({id(left), id(right)})
        elif not allow_non_key_terms:
            return None
        elif _spans_relations(term, left_relation, right_relation):
            # An EXISTS may add predicates on its local target, but a second
            # outer/local comparison would be another relationship binding.
            return None

    if key_term_count != len(expected) or matched != expected:
        return None
    return frozenset(allowed)


def _direct_template_pairs(
    terms: tuple[exp.Expression, ...],
    source: _ScopedRelation,
    target: _ScopedRelation,
    template: JoinTemplate,
    *,
    allow_non_key_terms: bool,
) -> frozenset[int] | None:
    """Match the direct key equalities of one Link template."""
    if template.kind != "direct":
        return None
    return _template_pairs(
        terms,
        source,
        target,
        template.source_keys,
        template.target_keys,
        allow_non_key_terms=allow_non_key_terms,
    )


def _template_candidates(
    source: _ScopedRelation,
    target: _ScopedRelation,
    catalog: SemanticCatalog,
) -> tuple[JoinTemplate, ...]:
    if source.relation.model is None or target.relation.model is None:
        return ()
    return tuple(
        template
        for template in catalog.join_templates
        if template.source_model == source.relation.model.name
        and template.target_model == target.relation.model.name
    )


def _public_link_hint(
    source: _ScopedRelation,
    target: _ScopedRelation,
    template: JoinTemplate,
    catalog: SemanticCatalog,
) -> str:
    """Return a caller-safe Link correction derived from the T-Box role."""
    navigation = catalog.navigation(template.source_model, template.navigation_name)
    hint = f"Use {source.alias}.{navigation.name} = {target.alias}."
    if template.kind == "through":
        hint += " Oda expands through Links privately."
    return hint


def _canonical_match(
    terms: tuple[exp.Expression, ...],
    source: _ScopedRelation,
    target: _ScopedRelation,
    catalog: SemanticCatalog,
    *,
    allow_non_key_terms: bool,
) -> tuple[JoinTemplate, Navigation, frozenset[int]] | None:
    """Return the unique Navigation whose direct typed pairs equal ``terms``."""
    matches: list[tuple[JoinTemplate, Navigation, frozenset[int]]] = []
    through_candidate = False
    candidates = _template_candidates(source, target, catalog)
    for template in candidates:
        if template.kind == "through":
            through_candidate = True
            continue
        allowed = _direct_template_pairs(
            terms, source, target, template, allow_non_key_terms=allow_non_key_terms
        )
        if allowed is not None:
            matches.append(
                (template, catalog.navigation(template.source_model, template.navigation_name), allowed)
            )
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise _error(
            "has an ambiguous canonical Link predicate.",
            "Use exactly one declared public Link predicate: source.link = target_alias.",
        )
    if through_candidate:
        if len(candidates) == 1:
            template = candidates[0]
            raise _error(
                "requires a canonical public Link predicate for a through relationship.",
                _public_link_hint(source, target, template, catalog),
            )
        raise _error(
            "requires a canonical public Link predicate for a through relationship.",
            "Use source.link = target_alias with the declared Link and target alias. "
            "Oda expands through Links privately.",
        )
    if len(candidates) == 1:
        template = candidates[0]
        raise _error(
            "requires a canonical public Link predicate.",
            _public_link_hint(source, target, template, catalog),
        )
    return None


def _join_source(
    join: exp.Join,
    target: _ScopedRelation,
    scope: _Scope,
) -> tuple[_ScopedRelation, tuple[exp.Expression, ...]]:
    on = join.args.get("on")
    if not isinstance(on, exp.Expression):
        raise _error("requires every JOIN to have an ON predicate.", "Use JOIN Model AS alias ON an explicit relationship predicate.")
    terms = _and_terms(on)
    aliases: list[_ScopedRelation] = []
    for column in _nodes_in_scope(on, exp.Column, set()):
        alias = _column_table_key(column)
        if alias and scope.relation(alias) is None:
            raise _error(f"references unknown alias {alias!r}.", "Declare the Model or CTE in this query scope first.")
        relation = scope.local_aliases.get(alias)
        if relation is not None and relation not in aliases:
            aliases.append(relation)
    if target not in aliases or len(aliases) != 2:
        raise _error(
            "requires each JOIN ON predicate to equal one canonical Link template.",
            "Use one declared public Link predicate: source.link = target_alias (for example, i.customer = c).",
        )
    query_source = next(relation for relation in aliases if relation != target)
    return query_source, terms


def _join_kind(join: exp.Join) -> str:
    """Accept only join operators with a defined root-retention contract."""
    side = join.args.get("side")
    kind = join.args.get("kind")
    method = join.args.get("method")
    side_token = str(side).upper() if side is not None else None
    kind_token = str(kind).upper() if kind is not None else None
    method_token = str(method).upper() if method is not None else None
    if method_token is not None or (side_token, kind_token) not in {
        (None, None),
        (None, "INNER"),
        ("LEFT", None),
        ("LEFT", "OUTER"),
    }:
        raise _error(
            "allows only INNER or LEFT relationship joins.",
            "Use INNER JOIN to require a related row or LEFT JOIN to retain the root row.",
        )
    return "LEFT" if side_token == "LEFT" else "INNER"


def _semantic_link_join(
    join: exp.Join,
    target: _ScopedRelation,
    scope: _Scope,
    catalog: SemanticCatalog,
) -> tuple[_ScopedRelation, _ScopedRelation, JoinTemplate, Navigation] | None:
    """Lower ``source.link = target_alias`` to catalog-private Link keys.

    The public Modeled SQL grammar names a T-Box Link.  Key columns are an
    implementation detail, so this runs before ordinary canonical-join
    validation and mutates only the compiler-owned AST.
    """
    on = join.args.get("on")
    if not (
        isinstance(on, exp.EQ)
        and isinstance(on.this, exp.Column)
        and isinstance(on.expression, exp.Column)
        and not on.expression.table
    ):
        return None
    source_alias = _column_table_key(on.this)
    if not source_alias:
        return None
    source = scope.local_aliases.get(source_alias)
    semantic_target = scope.local_aliases.get(_column_name_key(on.expression))
    if (
        source is None
        or semantic_target is None
        or source == semantic_target
        or (target != source and target != semantic_target)
        or source.relation.model is None
        or semantic_target.relation.model is None
    ):
        return None
    link_name = _column_name_key(on.this)
    try:
        navigation = catalog.navigation(source.relation.model.name, link_name)
    except OdaError:
        return None
    if navigation.target_model != semantic_target.relation.model.name:
        raise _error(
            f"uses Link {link_name!r} from {source.relation.model.name!r} with the wrong target Model.",
            f"Join {source.alias}.{link_name} only to an alias of {navigation.target_model}.",
        )
    template = catalog.join_template(source.relation.model.name, navigation.name)
    if template.kind != "direct":
        # The rewriter will materialize the bridge CTE and its two trusted key
        # predicates from this validated Link record.  The placeholder keeps
        # caller text free of bridge vocabulary during the remaining checks.
        join.set("on", exp.Boolean(this=True))
        return source, semantic_target, template, navigation
    predicates = [
        exp.EQ(
            this=exp.Column(this=exp.to_identifier(source_key), table=exp.to_identifier(source.alias)),
            expression=exp.Column(this=exp.to_identifier(target_key), table=exp.to_identifier(semantic_target.alias)),
        )
        for source_key, target_key in zip(template.source_keys, template.target_keys, strict=True)
    ]
    lowered = predicates[0]
    for predicate in predicates[1:]:
        lowered = exp.And(this=lowered, expression=predicate)
    join.set("on", lowered)
    return None


def _canonical_join(
    join: exp.Join,
    target: _ScopedRelation,
    scope: _Scope,
    catalog: SemanticCatalog,
) -> tuple[_ScopedRelation, _ScopedRelation, JoinTemplate, Navigation, frozenset[int]]:
    query_source, terms = _join_source(join, target, scope)
    match = _canonical_match(terms, query_source, target, catalog, allow_non_key_terms=False)
    if match is not None:
        template, navigation, allowed = match
        return query_source, target, template, navigation, allowed
    raise _error(
        "requires each JOIN ON predicate to equal one canonical Link template.",
        "Use one declared public Link predicate: source.link = target_alias (for example, i.customer = c).",
    )


def _validate_derived_relation_join(
    source: _ScopedRelation,
    target: _ScopedRelation,
    terms: tuple[exp.Expression, ...],
    scope: _Scope,
) -> frozenset[int]:
    """Allow only typed, direct equality comparisons between two derived results.

    A CTE/subquery is an analytical result, not an ontology Model.  Its public
    aliases can therefore be compared to another such result, but this must
    not become an escape hatch for Model navigation, computed join predicates,
    or generated internal keys.
    """
    if source.relation.model is not None or target.relation.model is not None:
        raise _error(
            "does not allow Model-to-Derived Relation joins.",
            "Join Models only with a canonical Link; compare two CTE or subquery outputs for analytical equality.",
        )

    source_columns: set[str] = set()
    target_columns: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for term in terms:
        if not isinstance(term, exp.EQ) or not isinstance(term.this, exp.Column) or not isinstance(term.expression, exp.Column):
            raise _error(
                "allows Derived Relation JOIN only with direct output-column equalities.",
                "Use CTE_or_subquery.left_output = CTE_or_subquery.right_output joined with AND.",
            )
        left, right = term.this, term.expression
        left_alias, right_alias = _column_table_key(left), _column_table_key(right)
        if left_alias == source.alias and right_alias == target.alias:
            source_column, target_column = left, right
        elif left_alias == target.alias and right_alias == source.alias:
            source_column, target_column = right, left
        else:
            raise _error(
                "allows Derived Relation JOIN only with direct output-column equalities.",
                "Compare one output column from each joined CTE or subquery alias.",
            )

        source_name = _column_name_key(source_column)
        target_name = _column_name_key(target_column)
        if (
            source_name in source_columns
            or target_name in target_columns
            or (source_name, target_name) in pairs
        ):
            raise _error(
                "does not allow duplicate Derived Relation JOIN output columns.",
                "Compare each output column at most once in the CTE-to-CTE JOIN predicate.",
            )
        source_columns.add(source_name)
        target_columns.add(target_name)
        pairs.add((source_name, target_name))
        source_type = _resolve_column(source_column, scope, set())
        target_type = _resolve_column(target_column, scope, set())
        _ensure_compatible(source_type, target_type, "Derived Relation JOIN")

    if not pairs:
        raise _error(
            "requires Derived Relation JOIN to contain an output-column equality.",
            "Compare one or more compatible CTE or subquery output columns with =.",
        )
    return frozenset()


def _through_start(
    source: _ScopedRelation,
    bridge: _ScopedRelation,
    catalog: SemanticCatalog,
    terms: tuple[exp.Expression, ...],
    join_kind: str,
) -> tuple[_PendingThroughJoin, frozenset[int]]:
    template = bridge.relation.bridge_template
    assert template is not None
    if source.relation.model is None or source.relation.model.name != template.source_model:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Start the generated bridge from its declared source Model and complete its target hop.",
        )
    allowed = _template_pairs(
        terms,
        source,
        bridge,
        template.source_keys,
        template.bridge_source_keys,
        allow_non_key_terms=False,
    )
    if allowed is None:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Use every generated source-to-bridge equality and no additional ON predicate.",
        )
    return (
        _PendingThroughJoin(
            source=source,
            bridge=bridge,
            join_kind=join_kind,
            template=template,
            navigation=catalog.navigation(template.source_model, template.navigation_name),
        ),
        allowed,
    )


def _through_finish(
    source: _ScopedRelation,
    target: _ScopedRelation,
    terms: tuple[exp.Expression, ...],
    pending: _PendingThroughJoin,
    scope: _Scope,
    state: _ValidationState,
    join_kind: str,
) -> frozenset[int]:
    if source != pending.bridge or target.relation.model is None or target.relation.model.name != pending.template.target_model:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Complete the generated bridge with its declared target Model and all target-key equalities.",
        )
    allowed = _template_pairs(
        terms,
        source,
        target,
        pending.template.bridge_target_keys,
        pending.template.target_keys,
        allow_non_key_terms=False,
    )
    if allowed is None:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Use every generated bridge-to-target equality and no additional ON predicate.",
        )
    if join_kind != pending.join_kind:
        raise _error(
            "requires both hops of a through relationship to use the same JOIN kind.",
            "Use INNER JOIN for both hops or LEFT JOIN for both hops of the generated Link fragment.",
        )
    state.joins.append(
        ValidatedJoin(
            scope_id=scope.scope_id,
            source_alias=pending.source.alias,
            target_alias=target.alias,
            source_relation_id=pending.source.relation_id,
            target_relation_id=target.relation_id,
            predicate_relation_ids=(
                pending.source.relation_id,
                source.relation_id,
                target.relation_id,
            ),
            join_kind=pending.join_kind,
            template=pending.template,
            navigation=pending.navigation,
        )
    )
    return allowed


def _validate_join_metadata(
    join: exp.Join,
    target: _ScopedRelation,
    scope: _Scope,
    state: _ValidationState,
    catalog: SemanticCatalog,
    pending: _PendingThroughJoin | None,
) -> tuple[frozenset[int], _PendingThroughJoin | None]:
    join_kind = _join_kind(join)
    semantic_through = None
    if pending is None and target.relation.bridge_template is None:
        semantic_through = _semantic_link_join(join, target, scope, catalog)
    if semantic_through is not None:
        source, semantic_target, template, navigation = semantic_through
        state.joins.append(
            ValidatedJoin(
                scope_id=scope.scope_id,
                source_alias=source.alias,
                target_alias=semantic_target.alias,
                source_relation_id=source.relation_id,
                target_relation_id=semantic_target.relation_id,
                predicate_relation_ids=(source.relation_id, semantic_target.relation_id),
                join_kind=join_kind,
                template=template,
                navigation=navigation,
                semantic_link=True,
                sql_target_alias=target.alias,
            )
        )
        return frozenset(), None
    source, terms = _join_source(join, target, scope)
    if target.relation.bridge_template is not None:
        if pending is not None or source.relation.bridge_template is not None:
            raise _error(
                "requires the full canonical Link bridge template for a through relationship.",
                "A generated bridge must start from its declared source Model.",
            )
        pending, allowed = _through_start(source, target, catalog, terms, join_kind)
        return allowed, pending

    if source.relation.bridge_template is not None:
        if pending is None:
            raise _error(
                "requires the full canonical Link bridge template for a through relationship.",
                "Join the generated bridge only as the complete two-hop Link fragment.",
        )
        return _through_finish(source, target, terms, pending, scope, state, join_kind), None

    if pending is not None:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Complete the generated bridge before joining another relation.",
        )
    if source.relation.model is None or target.relation.model is None:
        return _validate_derived_relation_join(source, target, terms, scope), None
    source, canonical_target, template, navigation, allowed = _canonical_join(join, target, scope, catalog)
    state.joins.append(
        ValidatedJoin(
            scope_id=scope.scope_id,
            source_alias=source.alias,
            target_alias=canonical_target.alias,
            source_relation_id=source.relation_id,
            target_relation_id=canonical_target.relation_id,
            predicate_relation_ids=(source.relation_id, canonical_target.relation_id),
            join_kind=join_kind,
            template=template,
            navigation=navigation,
        )
    )
    return allowed, None


def _canonical_exists_correlation(
    statement: exp.Select,
    scope: _Scope,
    catalog: SemanticCatalog,
    state: _ValidationState,
) -> frozenset[int]:
    """Allow hidden keys in EXISTS only for one outer/local Link correlation."""
    where = statement.args.get("where")
    if not isinstance(where, exp.Where) or not isinstance(where.this, exp.Expression):
        raise _error(
            "requires correlated EXISTS to use a canonical Link predicate.",
            "Correlate EXISTS or NOT EXISTS with one declared public Link predicate: source.link = target_alias.",
        )
    visible_for_lowering = scope.visible_aliases()
    local_relation_ids = {id(relation) for relation in scope.local_aliases.values()}
    semantic_pairs: list[tuple[_ScopedRelation, _ScopedRelation]] = []
    semantic_through_matches: list[
        tuple[_ScopedRelation, _ScopedRelation, JoinTemplate, Navigation]
    ] = []
    for term in _and_terms(where.this):
        if not (
            isinstance(term, exp.EQ)
            and isinstance(term.this, exp.Column)
            and isinstance(term.expression, exp.Column)
            and not term.expression.table
        ):
            continue
        source = visible_for_lowering.get(_column_table_key(term.this))
        target = visible_for_lowering.get(_column_name_key(term.expression))
        if (
            source is None
            or target is None
            or (id(source) not in local_relation_ids and id(target) not in local_relation_ids)
            or (id(source) in local_relation_ids and id(target) in local_relation_ids)
            or source.relation.model is None
            or target.relation.model is None
        ):
            continue
        try:
            navigation = catalog.navigation(source.relation.model.name, _column_name_key(term.this))
        except OdaError:
            continue
        if navigation.target_model != target.relation.model.name:
            raise _error(
                f"uses Link {navigation.name!r} with the wrong EXISTS target Model.",
                f"Correlate {source.alias}.{navigation.name} only with an alias of {navigation.target_model}.",
            )
        template = catalog.join_template(source.relation.model.name, navigation.name)
        if template.kind == "through":
            # Keep bridge vocabulary out of caller SQL.  The rewriter uses the
            # validated relation record to add its private bridge JOIN inside
            # this EXISTS scope after all ordinary semantic checks finish.
            term.replace(exp.Boolean(this=True))
            semantic_through_matches.append((source, target, template, navigation))
            continue
        predicates = [
            exp.EQ(
                this=exp.Column(this=exp.to_identifier(source_key), table=exp.to_identifier(source.alias)),
                expression=exp.Column(this=exp.to_identifier(target_key), table=exp.to_identifier(target.alias)),
            )
            for source_key, target_key in zip(template.source_keys, template.target_keys, strict=True)
        ]
        lowered = predicates[0]
        for predicate in predicates[1:]:
            lowered = exp.And(this=lowered, expression=predicate)
        term.replace(lowered)
        semantic_pairs.append((source, target))
    terms = _and_terms(where.this)
    for column in _nodes_in_scope(where.this, exp.Column, set()):
        alias = _column_table_key(column)
        if alias and scope.relation(alias) is None:
            raise _error(f"references unknown alias {alias!r}.", "Declare the Model or CTE in this query scope first.")
    visible = tuple(scope.visible_aliases().values())
    local_ids = {id(relation) for relation in scope.local_aliases.values()}
    matches: list[
        tuple[_ScopedRelation, _ScopedRelation, JoinTemplate, Navigation, frozenset[int], bool]
    ] = [
        (source, target, template, navigation, frozenset(), True)
        for source, target, template, navigation in semantic_through_matches
    ]
    outer = tuple(relation for relation in visible if id(relation) not in local_ids)
    local = tuple(relation for relation in visible if id(relation) in local_ids)
    candidates = semantic_pairs or (
        []
        if semantic_through_matches
        else [
            (outer_relation, local_relation)
            for outer_relation in outer
            for local_relation in local
        ]
    )
    for source, target in candidates:
        match = _canonical_match(terms, source, target, catalog, allow_non_key_terms=True)
        if match is not None:
            template, navigation, allowed = match
            matches.append((source, target, template, navigation, allowed, False))
    outer_aliases = frozenset(relation.alias for relation in outer)
    local_aliases = frozenset(relation.alias for relation in local)
    matches = [
        match
        for match in matches
        if not _has_noncanonical_cross_scope_term(terms, outer_aliases, local_aliases, match[4])
    ]
    if len(matches) == 1:
        source, target, template, navigation, allowed, semantic_link = matches[0]
        state.joins.append(
            ValidatedJoin(
                scope_id=scope.scope_id,
                source_alias=source.alias,
                target_alias=target.alias,
                source_relation_id=source.relation_id,
                target_relation_id=target.relation_id,
                predicate_relation_ids=(source.relation_id, target.relation_id),
                join_kind="EXISTS",
                template=template,
                navigation=navigation,
                semantic_link=semantic_link,
            )
        )
        return allowed
    if len(matches) > 1:
        raise _error(
            "has an ambiguous canonical Link correlation.",
            "Use exactly one declared public Link predicate between the outer and EXISTS aliases.",
        )
    raise _error(
        "requires correlated EXISTS to use a canonical Link predicate.",
        "Correlate EXISTS or NOT EXISTS with one declared public Link predicate: source.link = target_alias.",
    )


def _navigation_is_to_many(navigation: Navigation) -> bool:
    """Treat only an explicit at-most-one declaration as multiplicity-safe."""
    if navigation.targets_per_source is not None:
        return navigation.targets_per_source not in {"exactly_one", "zero_or_one"}
    if navigation.cardinality is not None:
        return navigation.cardinality not in {"1:1", "N:1"}
    return True


def _navigation_has_many_sources(navigation: Navigation) -> bool:
    """Whether walking a Link backward can repeat one target instance."""
    if navigation.sources_per_target is not None:
        return navigation.sources_per_target not in {"exactly_one", "zero_or_one"}
    if navigation.cardinality is not None:
        return navigation.cardinality not in {"1:1", "1:N"}
    return True


def _root_key_property_names(root: _ScopedRelation) -> frozenset[str]:
    if root.relation.model is None:
        return frozenset()
    return frozenset(key.removeprefix("__oda_") for key in root.relation.model.key_columns)


def _count_distinct_root_key_columns(
    aggregate: exp.Expression,
    root: _ScopedRelation,
) -> tuple[exp.Column, ...]:
    """Return a complete root-key DISTINCT count, including generated keys.

    Generated exploration statements use hidden keys only inside this aggregate
    shape.  They remain unavailable to arbitrary user projections and filters.
    """
    if not isinstance(aggregate, exp.Count) or not isinstance(aggregate.this, exp.Distinct):
        return ()
    expressions = tuple(aggregate.this.expressions)
    if len(expressions) == 1 and isinstance(expressions[0], exp.Tuple):
        expressions = tuple(expressions[0].expressions)
    if not expressions or not all(isinstance(expression, exp.Column) for expression in expressions):
        return ()
    columns = tuple(expressions)
    if any(_column_table_key(column) != root.alias for column in columns):
        return ()
    if root.relation.model is None:
        return ()
    names = tuple(_column_name_key(column) for column in columns)
    hidden_keys = root.relation.model.key_columns
    public_keys = tuple(key.removeprefix("__oda_") for key in hidden_keys)
    if names in (hidden_keys, public_keys):
        return columns
    return ()


def _count_distinct_root_key(aggregate: exp.Expression, root: _ScopedRelation) -> bool:
    return bool(_count_distinct_root_key_columns(aggregate, root))


def _validate_aggregate_grain(
    statement: exp.Select,
    scope: _Scope,
    root: _ScopedRelation,
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
    allows_internal_exploration_keys: bool,
) -> None:
    """Reject multiplicity-sensitive aggregates whose source grain can expand."""
    excluded = _excluded_scope_children(statement)
    for aggregate in _nodes_in_scope(statement, exp.AggFunc, excluded):
        columns = tuple(_nodes_in_scope(aggregate, exp.Column, set()))
        sources = _aggregate_sources(columns, scope)
        if _count_distinct_root_key(aggregate, root) or _count_distinct_complete_source_key(aggregate, sources):
            continue
        if _root_group_proof_covers_aggregate(aggregate, statement, sources, local_joins, local_derived_joins):
            continue
        if _aggregate_has_fanout_lineage(columns, scope):
            raise _fanout_error(local_joins, sources[0] if sources else root, columns)
        if is_duplicate_insensitive_extrema(
            aggregate,
            measure_alias=next(iter(sources)).alias if len(sources) == 1 else "",
            column_aliases=tuple(source.alias for source in sources),
        ):
            continue
        if not sources:
            continue
        if allows_internal_exploration_keys and all(source != root for source in sources):
            # Compiler-owned exploration aggregates root identities separately.
            # Its related-value counts are not user-authored semantic measures.
            continue
        if any(
            _source_has_fanout(source, columns, statement, scope, local_joins, local_derived_joins)
            for source in sources
        ):
            raise _fanout_error(local_joins, sources[0], columns)


def _aggregate_sources(columns: tuple[exp.Column, ...], scope: _Scope) -> tuple[_ScopedRelation, ...]:
    """Return each resolved aggregate source once, in query-expression order."""
    sources: dict[str, _ScopedRelation] = {}
    for column in columns:
        alias = _column_table_key(column)
        relation = scope.relation(alias) if alias else None
        if relation is not None:
            sources.setdefault(relation.relation_id, relation)
    return tuple(sources.values())


def _root_group_proof_covers_aggregate(
    aggregate: exp.AggFunc,
    statement: exp.Select,
    sources: tuple[_ScopedRelation, ...],
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
) -> bool:
    if len(sources) != 1 or local_joins or local_derived_joins or not isinstance(aggregate.this, exp.Column):
        return False
    source = sources[0]
    if _column_table_key(aggregate.this) != source.alias:
        return False
    group = statement.args.get("group")
    grouped_labels = (
        frozenset(
            _column_name_key(expression)
            for expression in group.expressions
            if isinstance(expression, exp.Column) and _column_table_key(expression) == source.alias
        )
        if isinstance(group, exp.Group)
        else frozenset()
    )
    return root_group_proof_covers(
        source.relation.root_group_proofs,
        measure_label=_column_name_key(aggregate.this),
        grouped_labels=grouped_labels,
    )


def _count_distinct_complete_source_key(
    aggregate: exp.Expression,
    sources: tuple[_ScopedRelation, ...],
) -> bool:
    """Allow identity counting only for the complete Key of one semantic source."""
    if len(sources) != 1:
        return False
    source = next(iter(sources))
    if source.relation.model is None:
        return False
    if not isinstance(aggregate, exp.Count) or not isinstance(aggregate.this, exp.Distinct):
        return False
    expressions = tuple(aggregate.this.expressions)
    if len(expressions) == 1 and isinstance(expressions[0], exp.Tuple):
        expressions = tuple(expressions[0].expressions)
    if not expressions or not all(isinstance(expression, exp.Column) for expression in expressions):
        return False
    names = tuple(_column_name_key(expression) for expression in expressions)
    complete_key = _root_key_property_names(source)
    return len(names) == len(complete_key) and frozenset(names) == complete_key


def _source_has_fanout(
    source: _ScopedRelation,
    columns: tuple[exp.Column, ...],
    statement: exp.Select,
    scope: _Scope,
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
) -> bool:
    return (
        any(
            _column_table_key(column) == source.alias
            and _column_name_key(column) in source.relation.fanout_columns
            for column in columns
        )
        or _relation_has_reachable_fanout(statement, scope, source, local_joins, local_derived_joins)
    )


def _relation_has_reachable_fanout(
    statement: exp.Select,
    scope: _Scope,
    source: _ScopedRelation,
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
) -> bool:
    reachable = {source.relation_id}
    fanout = False
    while True:
        additions: set[str] = set()
        if any(
            join.source_relation_id in reachable or join.target_relation_id in reachable
            for join in local_derived_joins
        ):
            return True
        for join in local_joins:
            if join.join_kind not in {"INNER", "LEFT"}:
                continue
            if join.source_relation_id in reachable and join.target_relation_id not in reachable:
                additions.add(join.target_relation_id)
                fanout = fanout or (
                    _navigation_is_to_many(join.navigation)
                    and not _to_many_target_is_key_bound(join, statement, scope)
                )
            if join.target_relation_id in reachable and join.source_relation_id not in reachable:
                additions.add(join.source_relation_id)
                fanout = fanout or _navigation_has_many_sources(join.navigation)
        if additions <= reachable:
            return fanout
        reachable.update(additions)


def _aggregate_has_fanout_lineage(columns: tuple[exp.Column, ...], scope: _Scope) -> bool:
    for column in columns:
        alias = _column_table_key(column)
        relation = scope.relation(alias) if alias else None
        if relation is not None and _column_name_key(column) in relation.relation.fanout_columns:
            return True
    return False


def _fanout_error(
    local_joins: tuple[ValidatedJoin, ...],
    measure_source: _ScopedRelation,
    columns: tuple[exp.Column, ...],
) -> OdaError:
    """Return a stable repair with only public Model, Key, and Link vocabulary."""
    context = ""
    if measure_source.relation.model is not None:
        model_name = measure_source.relation.model.name
        property_name = next(
            (
                _column_name_key(column)
                for column in columns
                if _column_table_key(column) == measure_source.alias
            ),
            None,
        )
        if property_name is not None and property_name.startswith("__oda_"):
            property_name = None
        link = next(
            (
                join.navigation.name
                for join in local_joins
                if join.source_relation_id == measure_source.relation_id and _navigation_is_to_many(join.navigation)
            ),
            None,
        )
        context = f"; measure {model_name}{f'.{property_name}' if property_name else ''} uses its {model_name} Key"
        context += ", whose uniqueness cannot be proven"
        if link is not None:
            context += f" through the {model_name}.{link} Link"
    else:
        context = "; a Derived Relation retains an unproven expanded measure"
    return _error(
        f"rejects a measure after a to-many Link fan-out{context}.",
        "Pre-aggregate by the root key in a CTE, aggregate a child measure, or use COUNT(DISTINCT root_key).",
    )


def _to_many_target_is_key_bound(
    join: ValidatedJoin,
    statement: exp.Select,
    scope: _Scope,
) -> bool:
    """Recognize the narrow query-local proof that a to-many target is one row."""
    target = scope.relation(join.target_alias)
    if target is None or target.relation.model is None:
        return False
    where = statement.args.get("where")
    return key_is_bound_to_single_values(
        where if isinstance(where, exp.Where) else None,
        relation_alias=target.alias,
        key_properties=_root_key_property_names(target),
        column_table_key=_column_table_key,
        column_name_key=_column_name_key,
    )


def _validate_with(
    statement: exp.Expression,
    ctes: Mapping[str, _Relation],
    catalog: SemanticCatalog,
    state: _ValidationState,
    query_config: QueryConfig,
) -> dict[str, _Relation]:
    visible_ctes = dict(ctes)
    with_expression = statement.args.get("with_")
    if not isinstance(with_expression, exp.With):
        return visible_ctes
    declared_cte_names: set[str] = set()
    for cte in with_expression.expressions:
        cte_name = cte.alias
        if not cte_name:
            raise _error("requires every CTE to have an alias.", "Write WITH name AS (SELECT ...).")
        cte_alias = cte.args.get("alias")
        cte_key = _alias_key(cte_alias, cte_name) if isinstance(cte_alias, exp.TableAlias) else cte_name.lower()
        if cte_key in declared_cte_names:
            raise _error(f"reuses CTE alias {cte_name!r}.", "Use a distinct alias for every CTE in one WITH clause.")
        declared_cte_names.add(cte_key)
        if isinstance(cte_alias, exp.TableAlias):
            _reject_alias_column_list(cte_alias)
        cte_query = cte.this
        if not isinstance(cte_query, (exp.Select, exp.Union)):
            raise _error("allows only SELECT or UNION CTE bodies.", "Use a read-only SELECT CTE body.")
        # CTEs are non-recursive and cannot correlate to their consumer.
        visible_ctes[cte_key] = _validate_query(cte_query, visible_ctes, {}, catalog, state, query_config)
    return visible_ctes


def _validate_select(
    statement: exp.Select,
    ctes: Mapping[str, _Relation],
    outer_aliases: Mapping[str, _ScopedRelation],
    catalog: SemanticCatalog,
    state: _ValidationState,
    query_config: QueryConfig,
    scope: _Scope,
    require_canonical_correlation: bool,
) -> _Relation:
    from_expression = statement.args.get("from_")
    if not isinstance(from_expression, exp.From) or from_expression.this is None:
        raise _error("requires a FROM semantic Model or CTE.", "Start the query with FROM Model AS alias.")
    if (
        _is_exists_query(statement)
        and len(statement.expressions) == 1
        and isinstance(statement.expressions[0], exp.Literal)
        and statement.expressions[0].is_number
    ):
        # EXISTS has no public result shape.  Canonicalize its conventional
        # SELECT 1 internally so the rest of the explicit-output validator
        # continues to operate on labelled projections.
        statement.set("expressions", [statement.expressions[0].as_("__oda_exists")])
    labels = tuple(_projection_label(projection) for projection in statement.expressions)
    output_label_keys = tuple(_projection_label_key(projection) for projection in statement.expressions)
    if len(output_label_keys) != len(set(output_label_keys)):
        raise _error("requires unique projection aliases.", "Give every projected expression a distinct AS alias.")
    output_labels = set(output_label_keys)
    root = _add_source(from_expression.this, ctes, catalog, scope, state, query_config)
    if root.relation.bridge_template is not None:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Use a generated bridge only between its declared source and target Model joins.",
        )
    join_start = len(state.joins)
    derived_joins: list[_DerivedJoin] = []
    allowed_internal_columns: set[int] = set()
    pending_through: _PendingThroughJoin | None = None

    for join in statement.args.get("joins") or []:
        if not isinstance(join, exp.Join) or join.this is None:
            raise _error("contains an invalid JOIN.", "Use JOIN Model AS alias ON a catalog-provided Link template.")
        target = _add_source(join.this, ctes, catalog, scope, state, query_config)
        derived_source: _ScopedRelation | None = None
        if target.relation.model is None:
            derived_source, _ = _join_source(join, target, scope)
        on = join.args.get("on")
        if isinstance(on, exp.Expression):
            for nested in _nested_expression_queries(on, set()):
                _validate_query(
                    nested,
                    dict(ctes),
                    scope.visible_aliases(),
                    catalog,
                    state,
                    query_config,
                    require_canonical_correlation=_is_exists_query(nested),
                )
            _validate_clause_expression_context(on, "JOIN ON")
        allowed, pending_through = _validate_join_metadata(
            join,
            target,
            scope,
            state,
            catalog,
            pending_through,
        )
        if derived_source is not None and derived_source.relation.model is None:
            derived_joins.append(_DerivedJoin(derived_source.relation_id, target.relation_id))
        allowed_internal_columns.update(allowed)
    if pending_through is not None:
        raise _error(
            "requires the full canonical Link bridge template for a through relationship.",
            "Complete the generated bridge with its declared target Model and all target-key equalities.",
        )
    excluded = _excluded_scope_children(statement)
    if require_canonical_correlation:
        allowed_internal_columns.update(_canonical_exists_correlation(statement, scope, catalog, state))

    if state.allows_internal_exploration_keys:
        for aggregate in _nodes_in_scope(statement, exp.AggFunc, excluded):
            for column in _count_distinct_root_key_columns(aggregate, root):
                if _column_name_key(column).startswith("__oda_"):
                    allowed_internal_columns.add(id(column))

    for column in _nodes_in_scope(statement, exp.Column, excluded):
        _resolve_column(column, scope, output_labels, frozenset(allowed_internal_columns))
    for nested in _nested_expression_queries(statement, excluded):
        _validate_query(
            nested,
            dict(ctes),
            scope.visible_aliases(),
            catalog,
            state,
            query_config,
            require_canonical_correlation=_is_exists_query(nested),
        )
    projection_types = _validate_select_expression_semantics(
        statement,
        scope,
        output_labels,
        state,
        frozenset(allowed_internal_columns),
    )
    _validate_grouping(statement, output_labels, excluded)
    local_joins = tuple(state.joins[join_start:])
    local_derived_joins = tuple(derived_joins)
    _validate_aggregate_grain(
        statement,
        scope,
        root,
        local_joins,
        local_derived_joins,
        state.allows_internal_exploration_keys,
    )

    columns = {
        label: semantic_type
        for label, semantic_type in zip(labels, projection_types, strict=True)
    }
    enum_values = {
        label: values
        for label, projection in zip(labels, statement.expressions, strict=True)
        if isinstance(projection.this, exp.Column)
        and (values := _column_enum_values(projection.this, scope, output_labels)) is not None
    }
    return _Relation(
        columns,
        enum_values=enum_values,
        output_label_keys=frozenset(output_label_keys),
        fanout_columns=_projection_fanout_columns(
            statement,
            scope,
            root,
            local_joins,
            local_derived_joins,
            labels,
        ),
        root_group_proofs=_projection_root_group_proofs(
            statement, root, labels, local_joins, local_derived_joins
        ),
    )


def _projection_root_group_proofs(
    statement: exp.Select,
    root: _ScopedRelation,
    labels: tuple[str, ...],
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
) -> tuple[RootGroupProof, ...]:
    projections = tuple(
        GrainProjection(
            label,
            _column_table_key(expression) if isinstance(expression, exp.Column) else None,
            _column_name_key(expression) if isinstance(expression, exp.Column) else None,
        )
        for label, projection in zip(labels, statement.expressions, strict=True)
        for expression in (projection.this if isinstance(projection, exp.Alias) else projection,)
    )
    group = statement.args.get("group")
    grouping_sources = (
        tuple(
            (_column_table_key(expression), _column_name_key(expression))
            if isinstance(expression, exp.Column) else None
            for expression in group.expressions
        )
        if isinstance(group, exp.Group)
        else ()
    )
    return derive_root_group_proofs(
        projections,
        root_alias=root.alias,
        root_key_properties=_root_key_property_names(root) if root.relation.model is not None else None,
        has_distinct_or_group=bool(statement.args.get("distinct") or statement.args.get("group")),
        grouping_sources=grouping_sources,
        inherited_proofs=root.relation.root_group_proofs,
        has_joins=bool(local_joins or local_derived_joins),
    )


def _projection_fanout_columns(
    statement: exp.Select,
    scope: _Scope,
    root: _ScopedRelation,
    local_joins: tuple[ValidatedJoin, ...],
    local_derived_joins: tuple[_DerivedJoin, ...],
    labels: tuple[str, ...],
) -> frozenset[str]:
    """Keep unsafe direct projections visible across a Derived Relation seam."""
    if (
        not _relation_has_reachable_fanout(statement, scope, root, local_joins, local_derived_joins)
        or _projection_restores_root_key_grain(statement, root)
    ):
        return frozenset(
            label
            for label, projection in zip(labels, statement.expressions, strict=True)
            if isinstance(projection, exp.Alias)
            if _expression_has_fanout_lineage(projection.this, scope)
        )
    return frozenset(
        label
        for label, projection in zip(labels, statement.expressions, strict=True)
        if isinstance(projection, exp.Alias)
        if not _has_nonwindowed_aggregate(projection.this, set())
        if _projection_reads_root_or_fanout_lineage(projection.this, root, scope)
    )


def _projection_restores_root_key_grain(statement: exp.Select, root: _ScopedRelation) -> bool:
    """Prove a SELECT DISTINCT/GROUP BY result has at most one row per root Key.

    This deliberately recognizes only a narrow structural proof: the result
    must retain every root-Key Property and must otherwise expose direct root
    Properties.  A child projection could make ``DISTINCT`` retain several
    rows for one root, so it is not a proof even when a root Key is present.
    """
    is_distinct = statement.args.get("distinct") is not None
    group = statement.args.get("group")
    is_grouped = isinstance(group, exp.Group)
    if not (is_distinct or is_grouped):
        return False
    root_keys = _root_key_property_names(root)
    if not root_keys:
        return False
    projected_keys: set[str] = set()
    for projection in statement.expressions:
        expression = projection.this if isinstance(projection, exp.Alias) else projection
        if not isinstance(expression, exp.Column) or _column_table_key(expression) != root.alias:
            return False
        projected_keys.add(_column_name_key(expression))
    if not root_keys <= projected_keys:
        return False
    if not is_grouped:
        return True
    grouped_columns = tuple(group.expressions)
    return all(
        isinstance(expression, exp.Column) and _column_table_key(expression) == root.alias
        for expression in grouped_columns
    ) and root_keys <= {_column_name_key(expression) for expression in grouped_columns}


def _projection_reads_root_or_fanout_lineage(
    expression: exp.Expression,
    root: _ScopedRelation,
    scope: _Scope,
) -> bool:
    for column in _nodes_in_scope(expression, exp.Column, set()):
        alias = _column_table_key(column)
        relation = scope.relation(alias) if alias else None
        if relation == root:
            return True
        if relation is not None and _column_name_key(column) in relation.relation.fanout_columns:
            return True
    return False


def _expression_has_fanout_lineage(expression: exp.Expression, scope: _Scope) -> bool:
    return _aggregate_has_fanout_lineage(_nodes_in_scope(expression, exp.Column, set()), scope)


def _combine_union_columns(left: _Relation, right: _Relation) -> _Relation:
    if tuple(left.columns) != tuple(right.columns):
        raise _error("requires UNION branches to have matching explicit output aliases.", "Give both UNION branches the same ordered AS aliases.")
    columns: dict[str, str] = {}
    for label in left.columns:
        try:
            columns[label] = _common_type(
                (left.columns[label], right.columns[label]),
                f"UNION output {label!r}",
            )
        except OdaError as exc:
            raise _error(
                f"UNION output {label!r} has incompatible semantic types "
                f"{_type_name(left.columns[label])} and {_type_name(right.columns[label])}.",
                "Make both UNION branches project compatible semantic types, or explicitly CAST one branch.",
            ) from exc
    return _Relation(
        columns,
        enum_values={
            label: values
            for label, values in left.enum_values.items()
            if right.enum_values.get(label) == values
        },
        output_label_keys=left.output_label_keys,
        fanout_columns=left.fanout_columns | right.fanout_columns,
    )


def _validate_union_owner(
    statement: exp.Union,
    relation: _Relation,
    ctes: Mapping[str, _Relation],
    scope: _Scope,
    catalog: SemanticCatalog,
    state: _ValidationState,
    query_config: QueryConfig,
) -> None:
    """Validate ORDER BY and nested expressions owned by a UNION node itself."""
    excluded = _excluded_scope_children(statement)
    for column in _nodes_in_scope(statement, exp.Column, excluded):
        _resolve_column(column, scope, set(relation.output_label_keys))
    for nested in _nested_expression_queries(statement, excluded):
        _validate_query(nested, dict(ctes), scope.visible_aliases(), catalog, state, query_config)
    order = statement.args.get("order")
    if isinstance(order, exp.Order):
        for ordered in order.expressions:
            if isinstance(ordered, exp.Ordered) and not _is_output_alias_reference(
                ordered.this, set(relation.output_label_keys)
            ):
                _validate_clause_expression_context(ordered.this, "ORDER BY")
                _expression_type(ordered.this, scope, set(relation.output_label_keys), state)


def _validate_query(
    statement: exp.Expression,
    ctes: Mapping[str, _Relation],
    outer_aliases: Mapping[str, _ScopedRelation],
    catalog: SemanticCatalog,
    state: _ValidationState,
    query_config: QueryConfig,
    require_canonical_correlation: bool = False,
) -> _Relation:
    """Validate one AST query node, recursively owning every nested scope once."""
    existing = state.processed_relations.get(id(statement))
    if existing is not None:
        return existing
    if not isinstance(statement, (exp.Select, exp.Union)):
        raise _error("allows only SELECT or UNION query scopes.", "Use a read-only SELECT or UNION subquery.")

    # Allocate before CTE recursion: the root stays scope_0 even when a CTE is
    # visited before its consumer.
    scope = state.new_scope(outer_aliases)
    # Compiler-owned identity survives AST copies and is independent of SELECT
    # traversal order (UNION and CTE nodes also participate in scope allocation).
    statement.meta["oda_scope_id"] = scope.scope_id
    _scope_budgets(statement, query_config)
    visible_ctes = _validate_with(statement, ctes, catalog, state, query_config)
    if isinstance(statement, exp.Union):
        left = _validate_query(statement.left, dict(visible_ctes), outer_aliases, catalog, state, query_config)
        right = _validate_query(statement.right, dict(visible_ctes), outer_aliases, catalog, state, query_config)
        relation = _combine_union_columns(left, right)
        _validate_union_owner(statement, relation, visible_ctes, scope, catalog, state, query_config)
    else:
        relation = _validate_select(
            statement,
            visible_ctes,
            outer_aliases,
            catalog,
            state,
            query_config,
            scope,
            require_canonical_correlation,
        )
    state.processed_relations[id(statement)] = relation
    return relation


def _validate_parameters(
    parameters: Mapping[str, object],
    parameter_types: Mapping[str, str],
    parameter_enum_values: Mapping[str, tuple[str, ...]],
) -> dict[str, object]:
    expected = set(parameter_types)
    supplied = set(parameters)
    missing = expected - supplied
    if missing:
        names = ", ".join(sorted(missing))
        raise _error(f"is missing parameter(s): {names}.", "Supply every named :parameter in the separate parameters object.")
    surplus = supplied - expected
    if surplus:
        names = ", ".join(sorted(surplus))
        raise _error(f"has unknown parameter(s): {names}.", "Remove parameters that are not referenced by this Modeled SQL query.")
    bound_parameters: dict[str, object] = {}
    for name, semantic_type in parameter_types.items():
        canonical_type = _canonical_type(semantic_type)
        raw_value = parameters[name]
        if canonical_type == "bool" and not isinstance(raw_value, bool):
            raise _error(
                f"has invalid value for parameter :{name}; expected {semantic_type}.",
                "Pass a JSON boolean for a boolean semantic Property; numeric values are not interchangeable.",
            )
        if canonical_type in _NUMERIC_TYPES and isinstance(raw_value, bool):
            raise _error(
                f"has invalid value for parameter :{name}; expected {semantic_type}.",
                "Pass a numeric value for a numeric semantic Property; JSON booleans are not interchangeable.",
            )
        adapter = _TYPE_ADAPTERS.get(semantic_type.lower())
        if adapter is None:
            raise _error(
                f"cannot safely validate parameter :{name} with semantic type {semantic_type!r}.",
                "Use a Property with a supported declared scalar type before binding this parameter.",
            )
        try:
            value = adapter.validate_python(parameters[name])
        except ValidationError as exc:
            raise _error(
                f"has invalid value for parameter :{name}; expected {semantic_type}.",
                f"Pass a value compatible with the semantic Property type {semantic_type}.",
            ) from exc
        if semantic_type.lower() == "enum":
            allowed_values = parameter_enum_values.get(name)
            if not allowed_values:
                raise _error(
                    f"cannot safely validate enum parameter :{name} without allowed values.",
                    "Declare enum value metadata on the semantic Property before binding this parameter.",
                )
            if value not in allowed_values:
                raise _error(
                    f"has invalid value for parameter :{name}; expected one of the declared enum values.",
                    f"Pass one of: {', '.join(allowed_values)}.",
                )
        bound_parameters[name] = value
    return bound_parameters


def parse_and_validate_modeled_sql(
    sql: str,
    parameters: Mapping[str, object],
    catalog: SemanticCatalog,
    query_config: QueryConfig,
    *,
    _allows_internal_exploration_keys: bool = False,
    _reject_caller_internal_vocabulary: bool = False,
) -> ValidatedModeledQuery:
    """Parse exactly one semantic read statement against a pinned catalog."""
    if not isinstance(sql, str) or not sql.strip():
        raise _error("requires sql to be a non-empty string.", "Provide one Modeled SQL SELECT statement.")
    if not isinstance(parameters, Mapping):
        raise _error("requires parameters to be an object.", "Pass named parameter values as a JSON object.")
    try:
        statements = sqlglot.parse(sql)
    except Exception as exc:
        raise _error("has invalid syntax.", "Repair the SQL syntax and keep to the documented Modeled SQL read profile.") from exc
    if len(statements) != 1:
        raise _error("accepts exactly one statement.", "Send one SELECT or UNION query; do not separate statements with semicolons.")
    statement = statements[0]
    diagnostics = _authoring_diagnostics(statement)
    try:
        validate_read_profile(statement, source_sql=sql)
    except OdaError as exc:
        _attach_authoring_diagnostics(exc, diagnostics)
        raise
    if _reject_caller_internal_vocabulary:
        for column in statement.find_all(exp.Column):
            if _column_name_key(column).startswith("__oda_"):
                raise _error(
                    "does not allow internal semantic keys in public Modeled SQL.",
                    "Use public Properties and declared T-Box Links such as source.link = target_alias.",
                    repair_class="internal_key_restricted",
                )
        for table in statement.find_all(exp.Table):
            table_identifier = table.this if isinstance(table.this, exp.Identifier) else None
            table_name = _identifier_key(table_identifier, table.name)
            if table_name.startswith("__oda_bridge_"):
                raise _error(
                    "does not allow generated bridge Models in public Modeled SQL.",
                    "Join endpoint Models with their declared T-Box Link; Oda expands through Links privately.",
                    repair_class="internal_key_restricted",
                )
    for placeholder in statement.find_all(exp.Placeholder):
        _parameter_name(placeholder)

    state = _ValidationState(
        allows_internal_exploration_keys=_allows_internal_exploration_keys,
    )
    try:
        relation = _validate_query(statement, {}, {}, catalog, state, query_config)
    except OdaError as exc:
        _attach_authoring_diagnostics(exc, diagnostics)
        raise
    placeholders = {_parameter_name(item) for item in statement.find_all(exp.Placeholder)}
    unresolved = placeholders - set(state.parameter_types)
    if unresolved:
        names = ", ".join(sorted(unresolved))
        raise _error(
            f"cannot infer a semantic type for parameter(s): {names}.",
            "Compare each named parameter directly with one qualified public Property.",
        )
    bound_parameters = _validate_parameters(parameters, state.parameter_types, state.parameter_enum_values)
    outer_limit = _literal_integer(
        statement.args["limit"].expression if isinstance(statement.args.get("limit"), exp.Limit) else None,
        "LIMIT",
    )
    return ValidatedModeledQuery(
        ast=statement,
        snapshot_hash=catalog.snapshot_hash,
        output_labels=tuple(relation.columns),
        output_types=dict(relation.columns),
        parameter_types=state.parameter_types,
        bound_parameters=bound_parameters,
        outer_limit=outer_limit,
        max_rows=query_config.max_rows,
        model_aliases=state.model_aliases,
        validated_joins=tuple(state.joins),
        allows_internal_exploration_keys=state.allows_internal_exploration_keys,
    )
