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
from dataclasses import dataclass
from typing import Mapping
from uuid import uuid4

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


@dataclass(frozen=True)
class _ResolvedSemanticRelation:
    """One physical table node resolved against its lexical CTE environment."""

    model: SemanticModel | None = None
    bridge: JoinTemplate | None = None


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


def _column_table_key(column: exp.Column) -> str:
    return _identifier_key(column.args.get("table"), column.table)


def _column_name_key(column: exp.Column) -> str:
    identifier = column.this if isinstance(column.this, exp.Identifier) else None
    return _identifier_key(identifier, column.name)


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


def _model_cte(
    model: SemanticModel,
    cte_name: str,
    required_hidden: frozenset[str],
) -> exp.CTE:
    source_alias = f"__oda_source_{_safe_suffix(model.name)}"
    projections: list[exp.Expression] = []
    hidden = tuple(item for item in model.hidden if item.name in required_hidden)
    for column in (*model.columns, *hidden):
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
    """Return all user CTE aliases only for collision-free generated names."""
    names: set[str] = set()
    for cte in statement.find_all(exp.CTE):
        alias = cte.args.get("alias")
        if isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier):
            names.add(_identifier_key(alias.this, alias.this.this))
    return frozenset(names)


def _cte_name_key(cte: exp.CTE) -> str:
    alias = cte.args.get("alias")
    assert isinstance(alias, exp.TableAlias) and isinstance(alias.this, exp.Identifier)
    return _identifier_key(alias.this, alias.this.this)


def _query_owner(node: exp.Expression) -> exp.Select | exp.Union | None:
    """Return the innermost query scope owning ``node``."""
    parent = node.parent
    while parent is not None:
        if isinstance(parent, (exp.Select, exp.Union)):
            return parent
        parent = parent.parent
    return None


def _owned_tables(query: exp.Select | exp.Union) -> list[exp.Table]:
    return [table for table in query.find_all(exp.Table) if _query_owner(table) is query]


def _direct_query_children(
    query: exp.Select | exp.Union,
    cte_bodies: frozenset[int],
) -> list[exp.Select | exp.Union]:
    """Return non-CTE nested query scopes owned by ``query`` in AST order."""
    return [
        child
        for child in query.find_all((exp.Select, exp.Union))
        if (
            child is not query
            and id(child) not in cte_bodies
            and _query_owner(child) is query
        )
    ]


def _resolve_semantic_relations(
    statement: exp.Expression,
    catalog: SemanticCatalog,
) -> dict[int, _ResolvedSemanticRelation | None]:
    """Resolve every Table with the same ordered lexical CTE rules as validation."""
    assert isinstance(statement, (exp.Select, exp.Union))
    resolved: dict[int, _ResolvedSemanticRelation | None] = {}

    def relation_for(
        table: exp.Table,
        visible_ctes: frozenset[str],
    ) -> _ResolvedSemanticRelation | None:
        if _table_name_key(table) in visible_ctes:
            return None
        try:
            return _ResolvedSemanticRelation(model=catalog.model(table.name))
        except OdaError:
            try:
                return _ResolvedSemanticRelation(bridge=catalog.bridge_template(table.name))
            except OdaError:
                return None

    def visit_query(query: exp.Select | exp.Union, inherited_ctes: frozenset[str]) -> None:
        visible_ctes = set(inherited_ctes)
        with_expression = query.args.get("with_")
        cte_bodies: set[int] = set()
        if isinstance(with_expression, exp.With):
            for cte in with_expression.expressions:
                assert isinstance(cte, exp.CTE)
                body = cte.this
                assert isinstance(body, (exp.Select, exp.Union))
                cte_bodies.add(id(body))
                # A non-recursive CTE body sees only preceding CTE aliases.
                visit_query(body, frozenset(visible_ctes))
                visible_ctes.add(_cte_name_key(cte))
        lexical_ctes = frozenset(visible_ctes)
        for table in _owned_tables(query):
            resolved[id(table)] = relation_for(table, lexical_ctes)
        for child in _direct_query_children(query, frozenset(cte_bodies)):
            visit_query(child, lexical_ctes)

    visit_query(statement, frozenset())
    return resolved


def _referenced_semantic_relations(
    resolved: Mapping[int, _ResolvedSemanticRelation | None],
) -> tuple[set[str], dict[str, JoinTemplate]]:
    models: set[str] = set()
    bridges: dict[str, JoinTemplate] = {}
    for relation in resolved.values():
        if relation is None:
            continue
        if relation.model is not None:
            models.add(relation.model.name)
        elif relation.bridge is not None:
            bridges[relation.bridge.bridge_model or relation.bridge.navigation_name] = relation.bridge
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
    resolved: Mapping[int, _ResolvedSemanticRelation | None],
    model_names: dict[str, str],
    bridge_names: dict[str, str],
) -> None:
    """Replace only catalog-recognised source Tables, retaining SQL aliases."""
    for table in list(statement.find_all(exp.Table)):
        relation = resolved.get(id(table))
        if relation is None:
            continue
        replacement_name: str | None = None
        if relation.model is not None:
            replacement_name = model_names.get(relation.model.name)
        elif relation.bridge is not None and relation.bridge.bridge_model is not None:
            replacement_name = bridge_names.get(relation.bridge.bridge_model)
        if replacement_name is None:
            continue
        replacement = exp.Table(this=_identifier(replacement_name))
        alias = table.args.get("alias")
        if isinstance(alias, exp.TableAlias):
            replacement.set("alias", alias.copy())
        table.replace(replacement)


def _root_row_keys(
    statement: exp.Expression,
    resolved: Mapping[int, _ResolvedSemanticRelation | None],
) -> tuple[tuple[str, ...], SemanticModel | None]:
    """Append stable hidden keys only for a simple, non-aggregate root Model."""
    if not isinstance(statement, exp.Select):
        return (), None
    if statement.args.get("joins") or statement.args.get("group") or statement.args.get("having"):
        return (), None
    if any(isinstance(node, exp.AggFunc) for node in statement.walk()):
        return (), None
    from_expression = statement.args.get("from_")
    root = from_expression.this if isinstance(from_expression, exp.From) else None
    if not isinstance(root, exp.Table):
        return (), None
    relation = resolved.get(id(root))
    if relation is None or relation.model is None:
        return (), None
    model = relation.model
    alias = root.alias
    if not alias:
        return (), None
    if statement.args.get("distinct"):
        alias_expression = root.args.get("alias")
        alias_identifier = (
            alias_expression.this if isinstance(alias_expression, exp.TableAlias) else None
        )
        alias_key = _identifier_key(
            alias_identifier if isinstance(alias_identifier, exp.Identifier) else None,
            alias,
        )
        visible_keys: dict[str, str] = {}
        for projection in statement.expressions:
            if not isinstance(projection, exp.Alias) or not isinstance(projection.this, exp.Column):
                continue
            column = projection.this
            if _column_table_key(column) != alias_key:
                continue
            output_alias = projection.args.get("alias")
            visible_keys[_column_name_key(column)] = _identifier_key(
                output_alias if isinstance(output_alias, exp.Identifier) else None,
                projection.alias,
            )
        key_labels = tuple(
            visible_keys.get(hidden_key.removeprefix("__oda_"), "")
            for hidden_key in model.key_columns
        )
        if all(key_labels):
            return key_labels, model
        return (), None
    key_columns = tuple(f"__oda_ref_{index}" for index in range(len(model.key_columns)))
    for output_name, hidden_name in zip(key_columns, model.key_columns, strict=True):
        statement.select(_qualified_column(hidden_name, alias).as_(output_name, quoted=True), copy=False)
    return key_columns, model


def _required_hidden_columns(
    validated: ValidatedModeledQuery,
    root_ref_model: SemanticModel | None,
) -> dict[str, frozenset[str]]:
    """Project only Link and row-reference keys proven necessary by validation."""
    required: dict[str, set[str]] = {}

    def add(relation_id: str, key_names: tuple[str, ...]) -> None:
        model_name = validated.model_aliases.get(relation_id)
        if model_name is not None:
            required.setdefault(model_name, set()).update(key_names)

    for join in validated.validated_joins:
        add(join.source_relation_id, join.template.source_keys)
        add(join.target_relation_id, join.template.target_keys)
    if root_ref_model is not None:
        required.setdefault(root_ref_model.name, set()).update(root_ref_model.key_columns)
    return {model: frozenset(columns) for model, columns in required.items()}


def _key_predicate(
    left_alias: str,
    left_keys: tuple[str, ...],
    right_alias: str,
    right_keys: tuple[str, ...],
) -> exp.Expression:
    """Build a trusted conjunction of compiler-owned semantic key equalities."""
    predicates = [
        exp.EQ(
            this=_qualified_column(left_key, left_alias),
            expression=_qualified_column(right_key, right_alias),
        )
        for left_key, right_key in zip(left_keys, right_keys, strict=True)
    ]
    result = predicates[0]
    for predicate in predicates[1:]:
        result = exp.And(this=result, expression=predicate)
    return result


def _materialize_semantic_through_joins(
    statement: exp.Expression,
    validated: ValidatedModeledQuery,
) -> None:
    """Expand public through-Link uses into private bridge joins before render."""
    pending = [
        join
        for join in validated.validated_joins
        if join.template.kind == "through" and join.semantic_link and join.join_kind != "EXISTS"
    ]
    used: set[int] = set()
    aliases = {table.alias_or_name.lower() for table in statement.find_all(exp.Table)}
    selects = {
        query.meta["oda_scope_id"]: query
        for query in statement.find_all(exp.Select)
        if "oda_scope_id" in query.meta
    }
    counter = 0
    for scope_id, query in selects.items():
        joins = list(query.args.get("joins") or [])
        if not joins:
            continue
        rewritten: list[exp.Join] = []
        for join in joins:
            target_alias = join.this.alias_or_name if isinstance(join.this, exp.Table) else ""
            match_index = next(
                (
                    index
                    for index, item in enumerate(pending)
                    if index not in used
                    and item.scope_id == scope_id
                    and (item.sql_target_alias or item.target_alias) == target_alias
                    and isinstance(join.args.get("on"), exp.Boolean)
                ),
                None,
            )
            if match_index is None:
                rewritten.append(join)
                continue
            item = pending[match_index]
            used.add(match_index)
            template = item.template
            assert template.bridge_model is not None
            while f"__oda_link_{counter}" in aliases:
                counter += 1
            bridge_alias = f"__oda_link_{counter}"
            aliases.add(bridge_alias)
            counter += 1
            bridge = exp.Table(
                this=_identifier(template.bridge_model),
                alias=exp.TableAlias(this=_identifier(bridge_alias)),
            )
            # The SQL JOIN target can be either endpoint of a public Link.
            # When the Link points from the newly joined Model back to an
            # already-present Model, materialize the bridge from the existing
            # target endpoint first.  Referencing the SQL target before its
            # JOIN would otherwise produce PostgreSQL's "missing FROM-clause"
            # error for valid reverse-order through navigation.
            joined_is_link_source = (item.sql_target_alias or item.target_alias) == item.source_alias
            if joined_is_link_source:
                bridge_on = _key_predicate(
                    item.target_alias,
                    template.target_keys,
                    bridge_alias,
                    template.bridge_target_keys,
                )
                endpoint_on = _key_predicate(
                    bridge_alias,
                    template.bridge_source_keys,
                    item.source_alias,
                    template.source_keys,
                )
            else:
                bridge_on = _key_predicate(
                    item.source_alias,
                    template.source_keys,
                    bridge_alias,
                    template.bridge_source_keys,
                )
                endpoint_on = _key_predicate(
                    bridge_alias,
                    template.bridge_target_keys,
                    item.target_alias,
                    template.target_keys,
                )
            bridge_join = exp.Join(
                this=bridge,
                on=bridge_on,
                side=join.args.get("side"),
                kind=join.args.get("kind"),
            )
            join.set("on", endpoint_on)
            rewritten.extend((bridge_join, join))
        query.set("joins", rewritten)
    if len(used) != len(pending):
        raise _error("a validated through Link join could not be located for rendering")

    exists_joins = [
        join
        for join in validated.validated_joins
        if join.template.kind == "through" and join.semantic_link and join.join_kind == "EXISTS"
    ]
    for item in exists_joins:
        query = selects.get(item.scope_id)
        if query is None:
            raise _error("a validated through Link EXISTS scope could not be located for rendering")
        template = item.template
        assert template.bridge_model is not None
        while f"__oda_link_{counter}" in aliases:
            counter += 1
        bridge_alias = f"__oda_link_{counter}"
        aliases.add(bridge_alias)
        counter += 1
        bridge = exp.Table(
            this=_identifier(template.bridge_model),
            alias=exp.TableAlias(this=_identifier(bridge_alias)),
        )
        bridge_on = exp.And(
            this=_key_predicate(
                item.source_alias,
                template.source_keys,
                bridge_alias,
                template.bridge_source_keys,
            ),
            expression=_key_predicate(
                bridge_alias,
                template.bridge_target_keys,
                item.target_alias,
                template.target_keys,
            ),
        )
        joins = list(query.args.get("joins") or [])
        joins.append(exp.Join(this=bridge, on=bridge_on, kind="INNER"))
        query.set("joins", joins)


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
    # ``identify=True`` quotes every identifier for deterministic physical SQL.
    # PostgreSQL folds *every* unquoted identifier before lookup, not only
    # projection aliases.  Apply that folding to the copied AST first so quoted
    # rendering preserves validation semantics for Model aliases, columns, and
    # ORDER/GROUP references.  Explicitly quoted identifiers, literals, and
    # placeholders deliberately remain untouched.
    for identifier in statement.find_all(exp.Identifier):
        if not identifier.args.get("quoted"):
            identifier.set("this", str(identifier.this).lower())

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
    if validated.snapshot_hash != catalog.snapshot_hash:
        raise _error("the validated query belongs to a different ontology snapshot")
    statement = validated.ast.copy()
    # The explicit semantic LIMIT is an admission budget, not a source of
    # truncation ambiguity.  The outer physical wrapper reinstates it at +1.
    statement.set("limit", None)
    _materialize_semantic_through_joins(statement, validated)
    resolved = _resolve_semantic_relations(statement, catalog)
    key_columns, root_ref_model = _root_row_keys(statement, resolved)
    required_hidden = _required_hidden_columns(validated, root_ref_model)
    user_ctes = _user_cte_names(statement)
    models, bridges = _referenced_semantic_relations(resolved)
    if validated.allows_internal_exploration_keys:
        for column in statement.find_all(exp.Column):
            if not column.name.startswith("__oda_"):
                continue
            alias = _column_table_key(column)
            for relation_id, model_name in validated.model_aliases.items():
                if relation_id.rsplit(".", 1)[-1] != alias:
                    continue
                if column.name not in catalog.model(model_name).hidden_columns:
                    continue
                # A validation capability issued only to fixed exploration
                # operations may use a complete root key in COUNT(DISTINCT).
                # Keep least-privilege CTE materialisation by adding exactly
                # that referenced hidden column, never every hidden mapping.
                required_hidden.setdefault(model_name, frozenset())
                required_hidden[model_name] = frozenset(
                    {*required_hidden[model_name], column.name}
                )
    model_names, bridge_names = _generated_names(models, bridges, user_ctes)
    _replace_validated_relations(statement, resolved, model_names, bridge_names)
    generated = [
        _model_cte(
            catalog.model(model),
            model_names[model],
            required_hidden.get(model, frozenset()),
        )
        for model in sorted(model_names)
    ]
    generated.extend(
        _bridge_cte(bridges[bridge_model], bridge_names[bridge_model])
        for bridge_model in sorted(bridge_names)
    )
    _prepend_ctes(statement, generated)
    inner_sql = _render_bound_sql(statement, dialect)
    requested_limit = (
        validated.outer_limit if validated.outer_limit is not None else validated.max_rows
    )
    effective_limit = min(requested_limit, validated.max_rows)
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
