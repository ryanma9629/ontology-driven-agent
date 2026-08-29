"""Semantic validation for snapshot-pinned Modeled SQL read queries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Mapping
from uuid import UUID

import sqlglot
from pydantic import TypeAdapter, ValidationError
from sqlglot import exp

from ...errors import OdaError
from ...runtime.config import QueryConfig
from .catalog import SemanticCatalog, SemanticModel
from .profile import validate_read_profile


@dataclass(frozen=True)
class ValidatedJoin:
    """A syntactically valid join, retained for canonical-Link validation in Task 4."""

    source_alias: str
    target_alias: str


@dataclass(frozen=True)
class ValidatedModeledQuery:
    """A query proven to stay inside one catalog-pinned read profile."""

    ast: exp.Expression
    output_labels: tuple[str, ...]
    parameter_types: dict[str, str]
    outer_limit: int | None
    model_aliases: dict[str, str]
    validated_joins: tuple[ValidatedJoin, ...]


@dataclass(frozen=True)
class _Relation:
    columns: dict[str, str]
    model: SemanticModel | None = None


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
    "uuid": TypeAdapter(UUID),
}


def _error(message: str, hint: str) -> OdaError:
    return OdaError("validation_error", f"Modeled SQL {message}", hint)


def _selects(statement: exp.Expression) -> list[exp.Select]:
    return list(statement.find_all(exp.Select))


def _projection_label(projection: exp.Expression) -> str:
    if not isinstance(projection, exp.Alias) or not projection.alias:
        raise _error(
            "requires every projection to use an explicit AS alias.",
            "Write each projection as expression AS unique_output_label.",
        )
    return projection.alias


def _literal_integer(expression: exp.Expression | None, field: str) -> int | None:
    if expression is None:
        return None
    if not isinstance(expression, exp.Literal) or expression.is_string:
        raise _error(
            f"requires {field} to be an integer literal.",
            f"Use a non-negative integer literal for {field} within the configured query budget.",
        )
    try:
        value = int(expression.this)
    except (TypeError, ValueError) as exc:
        raise _error(
            f"requires {field} to be an integer literal.",
            f"Use a non-negative integer literal for {field} within the configured query budget.",
        ) from exc
    if value < 0:
        raise _error(f"requires {field} to be non-negative.", f"Use {field} >= 0.")
    return value


def _outer_budgets(statement: exp.Expression, query_config: QueryConfig) -> int | None:
    limit = statement.args.get("limit")
    offset = statement.args.get("offset")
    outer_limit = _literal_integer(limit.expression if isinstance(limit, exp.Limit) else None, "LIMIT")
    outer_offset = _literal_integer(offset.expression if isinstance(offset, exp.Offset) else None, "OFFSET")
    if outer_limit is not None and outer_limit > query_config.max_rows:
        raise _error(
            f"LIMIT {outer_limit} exceeds query.max_rows ({query_config.max_rows}).",
            f"Lower LIMIT to at most {query_config.max_rows}.",
        )
    if outer_offset is not None and outer_offset > query_config.max_offset:
        raise _error(
            f"OFFSET {outer_offset} exceeds query.max_offset ({query_config.max_offset}).",
            f"Lower OFFSET to at most {query_config.max_offset}.",
        )
    return outer_limit


def _table_relation(table: exp.Table, ctes: Mapping[str, _Relation], catalog: SemanticCatalog) -> _Relation:
    name = table.name
    if name in ctes:
        return ctes[name]
    try:
        model = catalog.model(name)
    except OdaError as exc:
        raise _error(
            f"references unknown semantic Model {name!r}.",
            "Use an exact Model name returned by T-Box recall or get_ontology_entity; never use a physical table name.",
        ) from exc
    return _Relation({column.name: column.type for column in model.columns}, model)


def _relation_from_source(
    source: exp.Expression,
    ctes: Mapping[str, _Relation],
    catalog: SemanticCatalog,
    aliases: dict[str, _Relation],
    model_aliases: dict[str, str],
    joins: list[ValidatedJoin],
) -> None:
    if isinstance(source, exp.Table):
        explicit_alias = source.args.get("alias")
        if not isinstance(explicit_alias, exp.TableAlias):
            raise _error("requires an explicit alias for every Model or CTE.", "Write FROM Model AS alias.")
        alias = source.alias
        relation = _table_relation(source, ctes, catalog)
        if alias in aliases:
            raise _error(f"reuses alias {alias!r}.", "Use a distinct alias for every source relation.")
        aliases[alias] = relation
        if relation.model is not None:
            model_aliases[alias] = relation.model.name
        return
    if isinstance(source, exp.Subquery):
        alias = source.alias
        if not alias:
            raise _error("requires an alias for every subquery.", "Write FROM (SELECT ...) AS alias.")
        inner = source.this
        if not isinstance(inner, (exp.Select, exp.Union)):
            raise _error("allows only SELECT or UNION subqueries.", "Use a read-only SELECT subquery.")
        aliases[alias] = _Relation(_validate_query(inner, dict(ctes), catalog, model_aliases, joins).columns)
        return
    raise _error("does not allow this FROM source.", "Use a semantic Model, CTE, or SELECT subquery with an alias.")


def _resolve_column(column: exp.Column, aliases: Mapping[str, _Relation], output_labels: set[str]) -> str:
    alias = column.table
    name = column.name
    if not alias:
        if name in output_labels and isinstance(column.parent, exp.Ordered):
            return "unknown"
        raise _error(
            f"does not allow unqualified column {name!r}.",
            "Qualify every Property with its Model or CTE alias, for example i.invoice_id.",
        )
    relation = aliases.get(alias)
    if relation is None:
        raise _error(f"references unknown alias {alias!r}.", "Declare the Model or CTE in this query scope first.")
    if name.startswith("__oda_"):
        raise _error(
            f"does not allow internal semantic key {alias}.{name} outside canonical Link joins.",
            "Project, filter, group, and order only public Properties; use a catalog-provided Link join template for navigation.",
        )
    try:
        return relation.columns[name]
    except KeyError as exc:
        suffix = "public property" if relation.model is not None else "CTE output alias"
        raise _error(
            f"references unknown property {alias}.{name}.",
            f"Use a declared {suffix} and its exact spelling.",
        ) from exc


def _parameter_name(placeholder: exp.Placeholder) -> str:
    name = placeholder.name or str(placeholder.this)
    return name.lstrip(":")


def _parameter_types_in_comparisons(
    select: exp.Select,
    aliases: Mapping[str, _Relation],
    output_labels: set[str],
    parameter_types: dict[str, str],
) -> None:
    comparison_types = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)
    for comparison in _nodes_in_scope(select, comparison_types):
        left, right = comparison.this, comparison.expression
        if isinstance(left, exp.Column) and isinstance(right, exp.Placeholder):
            parameter_types[_parameter_name(right)] = _resolve_column(left, aliases, output_labels)
        elif isinstance(right, exp.Column) and isinstance(left, exp.Placeholder):
            parameter_types[_parameter_name(left)] = _resolve_column(right, aliases, output_labels)


def _nodes_in_scope(root: exp.Expression, node_types: type[exp.Expression] | tuple[type[exp.Expression], ...]) -> list[exp.Expression]:
    """Return matching AST nodes without leaking nested query scopes upward."""
    found: list[exp.Expression] = []

    def visit(node: exp.Expression) -> None:
        if node is not root and isinstance(node, (exp.Select, exp.Union)):
            return
        if isinstance(node, node_types):
            found.append(node)
        for child in node.iter_expressions():
            visit(child)

    visit(root)
    return found


def _validate_parameters(parameters: Mapping[str, object], parameter_types: Mapping[str, str]) -> None:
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
    for name, semantic_type in parameter_types.items():
        adapter = _TYPE_ADAPTERS.get(semantic_type.lower())
        if adapter is None or semantic_type == "unknown":
            continue
        try:
            adapter.validate_python(parameters[name])
        except ValidationError as exc:
            raise _error(
                f"has invalid value for parameter :{name}; expected {semantic_type}.",
                f"Pass a value compatible with the semantic Property type {semantic_type}.",
            ) from exc


def _validate_query(
    statement: exp.Expression,
    ctes: dict[str, _Relation],
    catalog: SemanticCatalog,
    model_aliases: dict[str, str],
    joins: list[ValidatedJoin],
) -> _Relation:
    if isinstance(statement, exp.Union):
        left = _validate_query(statement.left, dict(ctes), catalog, model_aliases, joins)
        right = _validate_query(statement.right, dict(ctes), catalog, model_aliases, joins)
        if tuple(left.columns) != tuple(right.columns):
            raise _error("requires UNION branches to have matching explicit output aliases.", "Give both UNION branches the same ordered AS aliases.")
        return left
    assert isinstance(statement, exp.Select)

    with_expression = statement.args.get("with_")
    if isinstance(with_expression, exp.With):
        for cte in with_expression.expressions:
            cte_name = cte.alias
            if not cte_name:
                raise _error("requires every CTE to have an alias.", "Write WITH name AS (SELECT ...).")
            cte_query = cte.this
            if not isinstance(cte_query, (exp.Select, exp.Union)):
                raise _error("allows only SELECT or UNION CTE bodies.", "Use a read-only SELECT CTE body.")
            ctes[cte_name] = _validate_query(cte_query, dict(ctes), catalog, model_aliases, joins)

    aliases: dict[str, _Relation] = {}
    from_expression = statement.args.get("from_")
    if not isinstance(from_expression, exp.From) or from_expression.this is None:
        raise _error("requires a FROM semantic Model or CTE.", "Start the query with FROM Model AS alias.")
    _relation_from_source(from_expression.this, ctes, catalog, aliases, model_aliases, joins)

    for join in statement.args.get("joins") or []:
        if not isinstance(join, exp.Join) or join.this is None:
            raise _error("contains an invalid JOIN.", "Use JOIN Model AS alias ON a catalog-provided Link template.")
        source_alias = next(reversed(aliases))
        _relation_from_source(join.this, ctes, catalog, aliases, model_aliases, joins)
        joins.append(ValidatedJoin(source_alias, next(reversed(aliases))))

    labels = tuple(_projection_label(projection) for projection in statement.expressions)
    if len(labels) != len(set(labels)):
        raise _error("requires unique projection aliases.", "Give every projected expression a distinct AS alias.")
    output_labels = set(labels)

    for column in _nodes_in_scope(statement, exp.Column):
        _resolve_column(column, aliases, output_labels)
    parameter_types: dict[str, str] = {}
    _parameter_types_in_comparisons(statement, aliases, output_labels, parameter_types)
    # Stash local parameter types for the caller without widening the relation API.
    statement.meta["oda_parameter_types"] = parameter_types
    return _Relation({label: "unknown" for label in labels})


def parse_and_validate_modeled_sql(
    sql: str,
    parameters: Mapping[str, object],
    catalog: SemanticCatalog,
    query_config: QueryConfig,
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
    validate_read_profile(statement)
    outer_limit = _outer_budgets(statement, query_config)
    model_aliases: dict[str, str] = {}
    joins: list[ValidatedJoin] = []
    relation = _validate_query(statement, {}, catalog, model_aliases, joins)
    parameter_types: dict[str, str] = {}
    for select in _selects(statement):
        parameter_types.update(select.meta.get("oda_parameter_types", {}))
    placeholders = {_parameter_name(item) for item in statement.find_all(exp.Placeholder)}
    unresolved = placeholders - set(parameter_types)
    if unresolved:
        names = ", ".join(sorted(unresolved))
        raise _error(
            f"cannot infer a semantic type for parameter(s): {names}.",
            "Compare each named parameter directly with one qualified public Property.",
        )
    _validate_parameters(parameters, parameter_types)
    return ValidatedModeledQuery(
        ast=statement,
        output_labels=tuple(relation.columns),
        parameter_types=parameter_types,
        outer_limit=outer_limit,
        model_aliases=model_aliases,
        validated_joins=tuple(joins),
    )
