"""Render validated Modeled SQL as PostgreSQL physical SQL.

The rewriter never accepts Agent-authored mappings.  It takes the AST already
validated against a pinned :class:`SemanticCatalog`, materialises the referenced
semantic Models as generated CTEs, and replaces only those validated Model (or
generated bridge) table references.  The resulting statement is trusted
server-side implementation detail; it is deliberately not part of a public
response or error.
"""

from __future__ import annotations

import re
from uuid import uuid4
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from ...errors import OdaError
from .catalog import JoinTemplate, SemanticCatalog, SemanticColumn, SemanticModel
from .validate import ValidatedModeledQuery


_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JSON_PATH = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*)$")


@dataclass(frozen=True)
class PhysicalOutputColumn:
    """A visible flat result column, named by its explicit semantic alias."""

    name: str


@dataclass(frozen=True)
class PhysicalQuery:
    """A bounded physical statement generated from one validated query."""

    sql: str
    output_columns: tuple[PhysicalOutputColumn, ...]
    effective_limit: int
    key_columns: tuple[str, ...] = ()


def _error(message: str) -> OdaError:
    return OdaError(
        "validation_error",
        f"Modeled SQL cannot render the requested semantic mapping: {message}",
        "Ask an ontology author to correct the Model mapping, then retry the semantic query.",
    )


def _identifier(value: str) -> exp.Identifier:
    return exp.to_identifier(value, quoted=True)


def _identifier_key(identifier: exp.Identifier | None, value: str) -> str:
    if isinstance(identifier, exp.Identifier) and identifier.args.get("quoted"):
        return value
    return value.lower()


def _table_name_key(table: exp.Table) -> str:
    identifier = table.this if isinstance(table.this, exp.Identifier) else None
    return _identifier_key(identifier, table.name)


def _safe_suffix(value: str) -> str:
    """Produce deterministic generated CTE aliases without trusting Model text."""
    result = re.sub(r"[^A-Za-z0-9_]", "_", value).lower()
    if not result or result[0].isdigit():
        result = f"m_{result}"
    return result


def _physical_table(source: str, alias: str) -> exp.Table:
    parts = source.split(".")
    if not parts or any(not _IDENTIFIER.fullmatch(part) for part in parts) or len(parts) > 2:
        raise _error("the physical relation is not a table or view identifier")
    table = exp.Table(this=_identifier(parts[-1]))
    if len(parts) == 2:
        table.set("db", _identifier(parts[0]))
    table.set("alias", exp.TableAlias(this=_identifier(alias)))
    return table


def _qualified_column(name: str, source_alias: str) -> exp.Column:
    return exp.Column(this=_identifier(name), table=_identifier(source_alias))


def _source_expression(column: SemanticColumn, source_alias: str) -> exp.Expression:
    """Parse trusted T-Box mapping text and qualify local physical columns."""
    source = column.source
    if _IDENTIFIER.fullmatch(source):
        return _qualified_column(source, source_alias)
    json_path = _JSON_PATH.fullmatch(source)
    if json_path:
        base, path = json_path.groups()
        return exp.Anonymous(
            this="JSONB_EXTRACT_PATH_TEXT",
            expressions=[
                _qualified_column(base, source_alias),
                *(exp.Literal.string(part) for part in path.split(".")),
            ],
        )
    try:
        expression = sqlglot.parse_one(source, read="postgres")
    except Exception as exc:  # pragma: no cover - defensive T-Box authoring failure
        raise _error(f"Property {column.name!r} has invalid source expression") from exc
    for physical_column in expression.find_all(exp.Column):
        if not physical_column.table:
            physical_column.set("table", _identifier(source_alias))
    return expression


def _model_cte(model: SemanticModel, cte_name: str) -> exp.CTE:
    source_alias = f"__oda_source_{_safe_suffix(model.name)}"
    projections: list[exp.Expression] = []
    for column in (*model.columns, *model.hidden):
        projections.append(_source_expression(column, source_alias).as_(column.name, quoted=True))
    if not projections:
        raise _error(f"Model {model.name!r} has no queryable columns")
    select = exp.select(*projections).from_(_physical_table(model.source, source_alias))
    return exp.CTE(this=select, alias=exp.TableAlias(this=_identifier(cte_name)))


def _bridge_cte(template: JoinTemplate, cte_name: str) -> exp.CTE:
    assert template.bridge_name is not None
    source_alias = f"__oda_bridge_source_{_safe_suffix(template.source_model)}_{_safe_suffix(template.navigation_name)}"
    projections = [
        _qualified_column(physical, source_alias).as_(semantic, quoted=True)
        for physical, semantic in zip(
            template.bridge_source_columns, template.bridge_source_keys, strict=True
        )
    ]
    projections.extend(
        _qualified_column(physical, source_alias).as_(semantic, quoted=True)
        for physical, semantic in zip(
            template.bridge_target_columns, template.bridge_target_keys, strict=True
        )
    )
    if not projections:  # pragma: no cover - catalog construction guarantees key arity
        raise _error("Link bridge has no typed key columns")
    select = exp.select(*projections).from_(_physical_table(template.bridge_name, source_alias))
    return exp.CTE(this=select, alias=exp.TableAlias(this=_identifier(cte_name)))


def _user_cte_names(statement: exp.Expression) -> frozenset[str]:
    names: set[str] = set()
    for cte in statement.find_all(exp.CTE):
        alias = cte.args.get("alias")
        if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier):
            names.add(_identifier_key(alias.this, alias.this.this))
    return frozenset(names)


def _referenced_semantic_relations(
    statement: exp.Expression,
    catalog: SemanticCatalog,
    user_ctes: frozenset[str],
) -> tuple[set[str], dict[str, JoinTemplate]]:
    models: set[str] = set()
    bridges: dict[str, JoinTemplate] = {}
    for table in statement.find_all(exp.Table):
        name_key = _table_name_key(table)
        if name_key in user_ctes:
            continue
        try:
            model = catalog.model(table.name)
        except OdaError:
            try:
                bridge = catalog.bridge_template(table.name)
            except OdaError:
                continue
            bridges[bridge.bridge_model or table.name] = bridge
        else:
            models.add(model.name)
    return models, bridges


def _generated_names(
    models: set[str],
    bridges: dict[str, JoinTemplate],
    user_ctes: frozenset[str],
) -> tuple[dict[str, str], dict[str, str]]:
    """Allocate deterministic, quoted generated names without CTE collisions."""
    used = set(user_ctes)

    def allocate(base: str) -> str:
        candidate = base
        number = 2
        while candidate.lower() in used:
            candidate = f"{base}_{number}"
            number += 1
        used.add(candidate.lower())
        return candidate

    model_names = {
        model: allocate(f"__oda_model_{_safe_suffix(model)}") for model in sorted(models)
    }
    bridge_names = {
        bridge_model: allocate(f"__oda_bridge_{_safe_suffix(bridge_model.removeprefix('__oda_bridge_'))}")
        for bridge_model in sorted(bridges)
    }
    return model_names, bridge_names


def _replace_validated_relations(
    statement: exp.Expression,
    catalog: SemanticCatalog,
    user_ctes: frozenset[str],
    model_names: dict[str, str],
    bridge_names: dict[str, str],
) -> None:
    """Replace only catalog-recognised source Tables, retaining SQL aliases."""
    for table in list(statement.find_all(exp.Table)):
        if _table_name_key(table) in user_ctes:
            continue
        replacement_name: str | None = None
        try:
            model = catalog.model(table.name)
        except OdaError:
            try:
                bridge = catalog.bridge_template(table.name)
            except OdaError:
                continue
            if bridge.bridge_model is not None:
                replacement_name = bridge_names.get(bridge.bridge_model)
        else:
            replacement_name = model_names.get(model.name)
        if replacement_name is None:
            continue
        replacement = exp.Table(this=_identifier(replacement_name))
        alias = table.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            replacement.set("alias", alias.copy())
        table.replace(replacement)


def _root_row_keys(
    statement: exp.Expression,
    catalog: SemanticCatalog,
) -> tuple[str, ...]:
    """Append stable hidden keys only for a simple, non-aggregate root Model."""
    if not isinstance(statement, exp.Select):
        return ()
    if statement.args.get("joins") or statement.args.get("group") or statement.args.get("having"):
        return ()
    if any(isinstance(node, exp.AggFunc) for node in statement.walk()):
        return ()
    from_expression = statement.args.get("from_")
    root = from_expression.this if isinstance(from_expression, exp.From) else None
    if not isinstance(root, exp.Table):
        return ()
    try:
        model = catalog.model(root.name)
    except OdaError:
        return ()
    alias = root.alias
    if not alias:
        return ()
    key_columns = tuple(f"__oda_ref_{index}" for index in range(len(model.key_columns)))
    for output_name, hidden_name in zip(key_columns, model.key_columns, strict=True):
        statement.select(_qualified_column(hidden_name, alias).as_(output_name, quoted=True), copy=False)
    return key_columns


def _prepend_ctes(statement: exp.Expression, generated: list[exp.CTE]) -> None:
    existing = statement.args.get("with_")
    existing_ctes = list(existing.expressions) if isinstance(existing, exp.With) else []
    recursive = bool(existing.args.get("recursive")) if isinstance(existing, exp.With) else False
    statement.set("with_", exp.With(expressions=[*generated, *existing_ctes], recursive=recursive))


def _render_bound_sql(statement: exp.Expression, dialect: str) -> str:
    """Render SQLGlot's PostgreSQL placeholders back to SQLAlchemy ``:name``.

    PostgreSQL rendering emits ``%(name)s`` placeholders, while ``text()``
    deliberately accepts only SQLAlchemy named binds.  Replacing unique
    temporary placeholder names after rendering avoids touching lookalike text
    in a user string literal.
    """
    marker = f"__oda_bind_{uuid4().hex}"
    original_names: list[str] = []
    for index, placeholder in enumerate(statement.find_all(exp.Placeholder)):
        original_names.append(str(placeholder.this))
        placeholder.set("this", f"{marker}_{index}")
    rendered = statement.sql(dialect=dialect, identify=True)
    for index, name in enumerate(original_names):
        rendered = rendered.replace(f"%({marker}_{index})s", f":{name}")
    return rendered


def rewrite_modeled_sql(
    validated: ValidatedModeledQuery,
    catalog: SemanticCatalog,
    dialect: str = "postgres",
) -> PhysicalQuery:
    """Rewrite one validated Modeled SQL AST into a bounded physical query."""
    if dialect != "postgres":
        raise _error("the configured physical target dialect is unsupported")
    statement = validated.ast.copy()
    # The explicit semantic LIMIT is an admission budget, not a source of
    # truncation ambiguity.  The outer physical wrapper reinstates it at +1.
    statement.set("limit", None)
    key_columns = _root_row_keys(statement, catalog)
    user_ctes = _user_cte_names(statement)
    models, bridges = _referenced_semantic_relations(statement, catalog, user_ctes)
    model_names, bridge_names = _generated_names(models, bridges, user_ctes)
    _replace_validated_relations(statement, catalog, user_ctes, model_names, bridge_names)
    generated = [
        _model_cte(catalog.model(model), model_names[model]) for model in sorted(model_names)
    ]
    generated.extend(
        _bridge_cte(bridges[bridge_model], bridge_names[bridge_model])
        for bridge_model in sorted(bridge_names)
    )
    _prepend_ctes(statement, generated)
    inner_sql = _render_bound_sql(statement, dialect)
    effective_limit = min(validated.outer_limit or validated.max_rows, validated.max_rows)
    bounded_sql = (
        f'SELECT * FROM ({inner_sql}) AS "__oda_result" '
        f"LIMIT {effective_limit + 1}"
    )
    return PhysicalQuery(
        sql=bounded_sql,
        output_columns=tuple(PhysicalOutputColumn(name) for name in validated.output_labels),
        effective_limit=effective_limit,
        key_columns=key_columns,
    )
