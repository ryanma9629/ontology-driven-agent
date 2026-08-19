"""Rewrite query_ontology DSL queries into SQLAlchemy Core SELECTs (SPEC §6).

The engine is mapping-only: it needs no database connection. It resolves
the DSL against the T-Box (SPEC §4/§5), builds the SQL with SQLAlchemy
Core, and reports the output columns so the executor can shape results
under T-Box names only.

Mapping rules (SPEC §5):
- Object Type source: table/view name (inline SQL rejected with a
  "use a view" hint).
- Property source: plain column, dotted JSON path (``meta.tier`` →
  ``jsonb_extract_path_text``), or raw SQL expression (anything else).
- Link source: ``via`` (FK; N:1/1:1 keeps the FK on the source side,
  1:N on the target side), ``join_table`` (M:N, two joins), or raw
  ``condition`` with ``{self}``/``{target}`` placeholders.
- Instance identity: the declared ``key``, defaulting to ``id``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from ..tbox.model import ObjectType, TBox
from .dsl import Query
from .errors import QueryError

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JSONPATH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*)$")

MAX_DEPTH = 3
MAX_ROWS = 100

_NUMERIC_TYPES = {"int", "float", "decimal"}


@dataclass(frozen=True)
class OutputColumn:
    """One result column, named by its T-Box path (e.g. ``customer.name``)."""

    path: str
    type: str


@dataclass
class CompiledQuery:
    statement: sa.Select
    output_columns: list[OutputColumn]
    truncated: bool
    effective_limit: int
    offset: int
    flat: bool = False  # True for aggregation: results are flat key/value rows


class _Builder:
    def __init__(self, tbox: TBox) -> None:
        self.tbox = tbox
        self.nodes: dict[tuple[str, ...], tuple[str, ObjectType, sa.FromClause]] = {}
        self.joins: list[tuple[sa.FromClause, Any]] = []
        self.where: list[Any] = []
        self.output: list[OutputColumn] = []
        self.select_columns: list[Any] = []
        self._table_uses: dict[str, int] = {}

    # -- tables ---------------------------------------------------------

    def table_for(self, source: str) -> sa.FromClause:
        """The first use of a table keeps its real name; repeats are aliased
        explicitly (``{source}_1``, ``{source}_2``, ...) — auto-generated
        alias names on TableClause render as bind-placeholder text.
        """
        if not _IDENT_RE.match(source):
            raise QueryError(
                "validation_error",
                f"object type source {source!r} must be a table or view name; "
                "use a SQL view for complex sources",
            )
        uses = self._table_uses.get(source, 0) + 1
        self._table_uses[source] = uses
        table = sa.table(source)
        if uses == 1:
            return table
        return table.alias(f"{source}_{uses - 1}")

    def col(self, table: sa.FromClause, name: str) -> sa.ColumnElement:
        """A column reference prefixed by the table's (or alias's) name."""
        return sa.literal_column(f"{table.name}.{name}")

    def key_col(self, ot: ObjectType, table: sa.FromClause) -> Any:
        key = ot.key or "id"
        if not _SIMPLE_IDENT_RE.match(key):
            raise QueryError("validation_error", f"key {key!r} must be a column name")
        return self.col(table, key)

    # -- link chains ----------------------------------------------------

    def node(self, chain: tuple[str, ...]) -> tuple[str, ObjectType, sa.FromClause]:
        """Resolve the object type at the end of *chain*, joining if new."""
        if chain in self.nodes:
            return self.nodes[chain]
        parent_name, parent_ot, parent_table = self.node(chain[:-1])
        link_name = chain[-1]
        if len(chain) > MAX_DEPTH:
            raise QueryError(
                "query_too_expensive",
                f"link chain {'.'.join(chain)!r} exceeds the maximum depth of {MAX_DEPTH}",
            )
        link = parent_ot.links.get(link_name)
        if link is None:
            raise QueryError(
                "unknown_concept", f"link {link_name!r} not found on object type {parent_name!r}"
            )
        target_ot = self.tbox.object_types.get(link.target)
        if target_ot is None:  # unreachable: T-Box validation guarantees targets exist
            raise QueryError(
                "unknown_concept", f"link {link_name!r} targets unknown object type {link.target!r}"
            )
        target_table = self.table_for(target_ot.source)
        self.joins.extend(self._join_pairs(link, parent_ot, parent_table, target_ot, target_table))
        node = (link.target, target_ot, target_table)
        self.nodes[chain] = node
        return node

    def _join_pairs(
        self,
        link: Any,
        src_ot: ObjectType,
        src_table: sa.FromClause,
        dst_ot: ObjectType,
        dst_table: sa.FromClause,
    ) -> list[tuple[sa.FromClause, Any]]:
        """The (from, condition) pairs that realize this link's join.

        ``via`` and ``condition`` links join the target table directly; an
        M:N ``join_table`` link produces two joins (source -> join table ->
        target) so the join table actually appears in the FROM clause.
        """
        src_key = self.key_col(src_ot, src_table)
        dst_key = self.key_col(dst_ot, dst_table)
        source = link.source
        if source.via is not None:
            if link.cardinality in ("1:1", "N:1"):
                # the FK lives on the source side
                return [(dst_table, self.col(src_table, source.via) == dst_key)]
            # "1:N": the FK lives on the target side
            return [(dst_table, src_key == self.col(dst_table, source.via))]
        if source.join_table is not None:
            join_table = self.table_for(source.join_table)
            return [
                (join_table, src_key == self.col(join_table, source.left)),
                (dst_table, self.col(join_table, source.right) == dst_key),
            ]
        if source.condition is not None:
            text = source.condition.replace("{self}", src_table.name).replace("{target}", dst_table.name)
            return [(dst_table, sa.text(text))]
        raise QueryError("validation_error", "link has no usable source")  # unreachable

    # -- properties -----------------------------------------------------

    def prop_expr(self, name: str, ot: ObjectType, table: sa.FromClause, ot_name: str) -> tuple[Any, str]:
        prop = ot.properties.get(name)
        if prop is None:
            raise QueryError(
                "unknown_concept", f"property {name!r} not found on object type {ot_name!r}"
            )
        source = prop.source or name
        if _SIMPLE_IDENT_RE.match(source):
            col = self.col(table, source)
        elif _JSONPATH_RE.match(source):
            base, _, rest = source.partition(".")
            col = sa.func.jsonb_extract_path_text(
                self.col(table, base), *[sa.literal(part) for part in rest.split(".")]
            )
        else:
            col = sa.literal_column(source)
        return col, prop.type

    def projection_expr(self, name: str, ot: ObjectType, table: sa.FromClause, ot_name: str) -> tuple[Any, str]:
        """Resolve a projected name: a declared property, or the key column."""
        if name in ot.properties:
            return self.prop_expr(name, ot, table, ot_name)
        if name == (ot.key or "id"):
            return self.key_col(ot, table), "key"
        raise QueryError(
            "unknown_concept", f"property {name!r} not found on object type {ot_name!r}"
        )

    def _checked(self, value: Any, ptype: str, path: str, op: str) -> Any:
        if ptype in _NUMERIC_TYPES:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: operator {op} expects a number for '{ptype}' property",
                )
        elif ptype == "boolean":
            if not isinstance(value, bool):
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: operator {op} expects a boolean for 'boolean' property",
                )
        return value

    def value_condition(self, col: Any, ptype: str, path: str, cond: Any) -> Any:
        if isinstance(cond, bool) or isinstance(cond, (str, int, float)):
            return col == self._checked(cond, ptype, path, "$eq")
        if isinstance(cond, list):
            for item in cond:
                self._checked(item, ptype, path, "$in")
            return col.in_(cond)
        parts: list[Any] = []
        for op, value in cond.items():
            if op == "$in":
                for item in value:
                    self._checked(item, ptype, path, op)
                parts.append(col.in_(value))
            elif op == "$contains":
                if not isinstance(value, str):
                    raise QueryError(
                        "validation_error", f"filter {path!r}: $contains expects a string"
                    )
                parts.append(col.ilike(f"%{value}%"))
            else:
                checked = self._checked(value, ptype, path, op)
                parts.append(
                    {
                        "$eq": col == checked,
                        "$ne": col != checked,
                        "$gt": col > checked,
                        "$lt": col < checked,
                        "$gte": col >= checked,
                        "$lte": col <= checked,
                    }[op]
                )
        return sa.and_(*parts)

    def resolve_path_expr(self, path: str) -> tuple[Any, str]:
        """Resolve a dotted path (link.property / key) to a column expression."""
        segments = path.split(".")
        chain: tuple[str, ...] = ()
        for seg in segments[:-1]:
            chain = chain + (seg,)
            self.node(chain)
        name, ot, table = self.node(chain)
        leaf = segments[-1]
        if leaf in ot.links:
            raise QueryError(
                "validation_error",
                f"cannot use link {leaf!r} directly; use {path}.<property> instead",
            )
        if leaf in ot.properties:
            return self.prop_expr(leaf, ot, table, name)
        if leaf == (ot.key or "id"):
            # the instance key is always addressable
            return self.key_col(ot, table), "key"
        raise QueryError(
            "unknown_concept", f"property {leaf!r} not found on object type {name!r}"
        )

    def filter_condition(self, path: str, cond: Any) -> Any:
        col, ptype = self.resolve_path_expr(path)
        return self.value_condition(col, ptype, path, cond)

    # -- aggregation ----------------------------------------------------

    def _aggregate_expr(self, spec: Any) -> tuple[Any, str]:
        """The SQL aggregate function expression and its output type."""
        fn = getattr(sa.func, spec.function)
        if spec.function == "count" and spec.property_ is None:
            return fn(), "int"
        col, ptype = self.resolve_path_expr(spec.property_)
        if spec.function in ("sum", "avg") and ptype not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"aggregate '{spec.function}' on {spec.property_!r} requires a "
                f"numeric type, got '{ptype}'",
            )
        if spec.function == "count":
            return fn(col), "int"
        if spec.function in ("sum", "avg"):
            return fn(col), "decimal"
        return fn(col), ptype  # min / max keep the property type

    def finish_aggregate(self, query: Query) -> CompiledQuery:
        name, ot, table = self.node(())
        group: list[tuple[Any, str, str]] = [
            (self.resolve_path_expr(path)[0], path, self.resolve_path_expr(path)[1])
            for path in query.group_by
        ]
        aliases = [spec.effective_alias for spec in query.aggregate]
        agg: list[tuple[Any, str, str]] = []
        for spec in query.aggregate:
            expr, atype = self._aggregate_expr(spec)
            agg.append((expr, spec.effective_alias, atype))

        order_by: list[Any] = []
        for spec in query.order_by:
            target = None
            if spec.property in aliases:
                target = agg[aliases.index(spec.property)][0]
            else:
                for expr, path, _ptype in group:
                    if path == spec.property:
                        target = expr
                        break
            if target is None:
                raise QueryError(
                    "validation_error",
                    f"order_by {spec.property!r} must be a group key or aggregate "
                    f"alias ({aliases + [p for _, p, _ in group]})",
                )
            order_by.append(target.desc() if spec.direction == "desc" else target.asc())

        having: list[Any] = []
        for key, cond in query.having.items():
            expr, atype = next((e, t) for (e, a, t) in agg if a == key)
            having.append(self.value_condition(expr, atype, key, cond))

        if len(self.nodes) - 1 > MAX_DEPTH:
            raise QueryError(
                "query_too_expensive",
                f"query uses {len(self.nodes) - 1} joins, exceeding the limit of {MAX_DEPTH}",
            )

        columns = group + agg
        labeled = [expr.label(f"o{i}") for i, (expr, _, _) in enumerate(columns)]
        stmt: sa.Select = sa.select(*labeled).select_from(table)
        for target, condition in self.joins:
            stmt = stmt.join(target, condition)
        if self.where:
            stmt = stmt.where(sa.and_(*self.where))
        if group:
            stmt = stmt.group_by(*(expr for expr, _, _ in group))
        if having:
            stmt = stmt.having(sa.and_(*having))
        for order in order_by:
            stmt = stmt.order_by(order)

        effective_limit = min(query.limit, MAX_ROWS)
        truncated = query.limit > MAX_ROWS
        stmt = stmt.limit(effective_limit).offset(query.offset)
        output = [
            OutputColumn(path, ptype) for _, path, ptype in group
        ] + [OutputColumn(alias, atype) for _, alias, atype in agg]
        return CompiledQuery(stmt, output, truncated, effective_limit, query.offset, flat=True)

    # -- projection -----------------------------------------------------

    def _default_props(self, ot: ObjectType) -> list[str]:
        key = ot.key or "id"
        props = list(ot.properties)
        if key not in props:
            props = [key, *props]
        return props

    def add_projection(self, query: Query) -> None:
        name, ot, table = self.node(())
        props = list(query.project) if query.project is not None else self._default_props(ot)
        for prop in props:
            col, ptype = self.projection_expr(prop, ot, table, name)
            self.output.append(OutputColumn(prop, ptype))
            self.select_columns.append(col)
        for traverse in query.traverse:
            if traverse.link not in ot.links:
                raise QueryError(
                    "unknown_concept", f"link {traverse.link!r} not found on object type {name!r}"
                )
            link = ot.links[traverse.link]
            if link.cardinality in ("1:N", "M:N"):
                raise QueryError(
                    "validation_error",
                    f"cannot traverse {traverse.link!r} inline: cardinality "
                    f"{link.cardinality} would multiply rows and break LIMIT semantics; "
                    "query the target type separately instead",
                )
            t_name, t_ot, t_table = self.node((traverse.link,))
            t_props = list(traverse.project) if traverse.project is not None else self._default_props(t_ot)
            for prop in t_props:
                col, ptype = self.projection_expr(prop, t_ot, t_table, t_name)
                self.output.append(OutputColumn(f"{traverse.link}.{prop}", ptype))
                self.select_columns.append(col)

    # -- finish ---------------------------------------------------------

    def finish(self, query: Query) -> CompiledQuery:
        name, ot, table = self.node(())
        order_by: list[Any] = []
        for spec in query.order_by:
            if spec.property not in ot.properties:
                raise QueryError(
                    "unknown_concept",
                    f"property {spec.property!r} not found on object type {name!r}",
                )
            col, _ = self.prop_expr(spec.property, ot, table, name)
            order_by.append(col.desc() if spec.direction == "desc" else col.asc())

        labeled = [col.label(f"o{i}") for i, col in enumerate(self.select_columns)]
        stmt: sa.Select = sa.select(*labeled).select_from(table)
        for target, condition in self.joins:
            stmt = stmt.join(target, condition)
        if self.where:
            stmt = stmt.where(sa.and_(*self.where))
        for order in order_by:
            stmt = stmt.order_by(order)

        effective_limit = min(query.limit, MAX_ROWS)
        truncated = query.limit > MAX_ROWS
        stmt = stmt.limit(effective_limit).offset(query.offset)
        return CompiledQuery(stmt, self.output, truncated, effective_limit, query.offset)


def build_query(tbox: TBox, query: Query) -> CompiledQuery:
    """Compile a DSL query into a CompiledQuery (SQL + output column map)."""
    base_ot = tbox.object_types.get(query.select)
    if base_ot is None:
        raise QueryError("unknown_concept", f"unknown object type {query.select!r}")

    builder = _Builder(tbox)
    builder.nodes[()] = (query.select, base_ot, builder.table_for(base_ot.source))

    for path, cond in query.where.items():
        builder.where.append(builder.filter_condition(path, cond))

    if query.group_by or query.aggregate:
        return builder.finish_aggregate(query)

    builder.add_projection(query)

    joins = len(builder.nodes) - 1
    if joins > MAX_DEPTH:
        raise QueryError(
            "query_too_expensive",
            f"query uses {joins} joins, exceeding the limit of {MAX_DEPTH}",
        )

    return builder.finish(query)
