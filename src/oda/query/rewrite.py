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
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from ..tbox.model import ObjectType, TBox
from .dsl import Query
from .errors import QueryError

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JSONPATH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*)$")

_NUMERIC_TYPES = {"int", "float", "decimal"}


@dataclass(frozen=True)
class OutputColumn:
    """One result column, named by its T-Box path (e.g. ``customer.name``)."""

    path: str
    type: str
    internal: bool = False  # hidden column (e.g. the base key for N+1 traverses)


@dataclass
class TraversePlan:
    """A 1:N / M:N traverse executed as a follow-up query (N+1)."""

    link_name: str
    cardinality: str
    statement: sa.Select  # selects [group_key, *projected]; WHERE group_key IN :keys
    output_names: list[str]


@dataclass
class ResolvedPath:
    """A dotted path resolved to SQL, without building a full query."""

    base_table: sa.FromClause
    joins: list[tuple[sa.FromClause, Any]]
    expr: Any
    ptype: str
    source_form: str  # column | jsonpath | expression | key


@dataclass
class CompiledQuery:
    statement: sa.Select
    output_columns: list[OutputColumn]
    truncated: bool
    effective_limit: int
    offset: int
    flat: bool = False  # True for aggregation: results are flat key/value rows
    traverse_plans: list[TraversePlan] = field(default_factory=list)
    key_path: Optional[str] = None  # base instance key column path (N+1 matching)
    include_refs: bool = False  # row-level attribution refs requested (answer grounding)


class _Builder:
    def __init__(
        self,
        tbox: TBox,
        max_depth: Optional[int] = None,
        max_rows: Optional[int] = None,
    ) -> None:
        from ..config import DEFAULT_CONFIG

        qc = DEFAULT_CONFIG.query
        self.tbox = tbox
        self.nodes: dict[tuple[str, ...], tuple[str, ObjectType, sa.FromClause]] = {}
        self.joins: list[tuple[sa.FromClause, Any]] = []
        self.where: list[Any] = []
        self.output: list[OutputColumn] = []
        self.select_columns: list[Any] = []
        self.traverse_plans: list[TraversePlan] = []
        self.key_path: Optional[str] = None
        self._table_uses: dict[str, int] = {}
        self._max_depth = qc.max_depth if max_depth is None else max_depth
        self._max_rows = qc.max_rows if max_rows is None else max_rows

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
        if len(chain) > self._max_depth:
            raise QueryError(
                "query_too_expensive",
                f"link chain {'.'.join(chain)!r} exceeds the maximum depth of {self._max_depth}",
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
        if spec.distinct:
            col = sa.distinct(col)
        if spec.function in ("sum", "avg", "median") and ptype not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"aggregate '{spec.function}' on {spec.property_!r} requires a "
                f"numeric type, got '{ptype}'",
            )
        if spec.function == "median":
            return sa.func.percentile_cont(0.5).within_group(col), "decimal"
        if spec.function == "count":
            return fn(col), "int"
        if spec.function in ("sum", "avg"):
            return fn(col), "decimal"
        return fn(col), ptype  # min / max keep the property type

    def finish_aggregate(self, query: Query, include_refs: bool = False) -> CompiledQuery:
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

        if len(self.nodes) - 1 > self._max_depth:
            raise QueryError(
                "query_too_expensive",
                f"query uses {len(self.nodes) - 1} joins, exceeding the limit of {self._max_depth}",
            )

        columns = group + agg
        output = [
            OutputColumn(path, ptype) for _, path, ptype in group
        ] + [OutputColumn(alias, atype) for _, alias, atype in agg]
        effective_limit = min(query.limit, self._max_rows)
        truncated = query.limit > self._max_rows

        if query.top_n is not None:
            return self._finish_top_n(
                query, group, agg, having, output, effective_limit, truncated, include_refs
            )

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

        stmt = stmt.limit(effective_limit).offset(query.offset)
        return CompiledQuery(
            stmt, output, truncated, effective_limit, query.offset, flat=True,
            include_refs=include_refs,
        )

    def _finish_top_n(
        self,
        query: Query,
        group: list[tuple[Any, str, str]],
        agg: list[tuple[Any, str, str]],
        having: list[Any],
        output: list[OutputColumn],
        effective_limit: int,
        truncated: bool,
        include_refs: bool = False,
    ) -> CompiledQuery:
        """Top-N per group via ROW_NUMBER in the aggregated select.

        Level 1: grouped SELECT with the window function (window functions
        evaluate after GROUP BY, so they can reference the aggregates).
        Level 2: filter ``__rn <= per_group`` and re-order.
        """
        name, ot, table = self.node(())
        columns = group + agg
        group_index = {path: i for i, (_, path, _) in enumerate(group)}
        agg_index = {alias: i for i, (_, alias, _) in enumerate(agg)}

        partition = [group[group_index[p]][0] for p in query.top_n.partition_by]
        window_order: list[Any] = []
        for spec in query.top_n.order_by:
            if spec.property in agg_index:
                expr = agg[agg_index[spec.property]][0]
            elif spec.property in group_index:
                expr = group[group_index[spec.property]][0]
            else:  # unreachable: validated at DSL level
                raise QueryError(
                    "validation_error",
                    f"top_n order_by {spec.property!r} must be a group key or aggregate alias",
                )
            window_order.append(expr.desc() if spec.direction == "desc" else expr.asc())

        rank = sa.func.row_number().over(
            partition_by=partition, order_by=window_order
        ).label("__rn")
        inner: sa.Select = sa.select(
            *[expr.label(f"o{i}") for i, (expr, _, _) in enumerate(columns)], rank
        ).select_from(table)
        for target, condition in self.joins:
            inner = inner.join(target, condition)
        if self.where:
            inner = inner.where(sa.and_(*self.where))
        if group:
            inner = inner.group_by(*(expr for expr, _, _ in group))
        if having:
            inner = inner.having(sa.and_(*having))
        sub = inner.subquery()

        outer: sa.Select = sa.select(
            *(sub.c[f"o{i}"] for i in range(len(columns)))
        ).select_from(sub)
        outer = outer.where(sub.c["__rn"] <= query.top_n.per_group)
        for spec in query.top_n.partition_by:
            outer = outer.order_by(sub.c[f"o{group_index[spec]}"])
        for spec in query.top_n.order_by:
            if spec.property in agg_index:
                index = len(group) + agg_index[spec.property]
            else:
                index = group_index[spec.property]
            col = sub.c[f"o{index}"]
            outer = outer.order_by(col.desc() if spec.direction == "desc" else col.asc())

        outer = outer.limit(effective_limit).offset(query.offset)
        return CompiledQuery(
            outer, output, truncated, effective_limit, query.offset, flat=True,
            include_refs=include_refs,
        )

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
                self._defer_traverse(name, ot, table, traverse, link)
                continue
            t_name, t_ot, t_table = self.node((traverse.link,))
            t_props = list(traverse.project) if traverse.project is not None else self._default_props(t_ot)
            for prop in t_props:
                col, ptype = self.projection_expr(prop, t_ot, t_table, t_name)
                self.output.append(OutputColumn(f"{traverse.link}.{prop}", ptype))
                self.select_columns.append(col)

    def _defer_traverse(
        self,
        base_name: str,
        base_ot: ObjectType,
        base_table: sa.FromClause,
        traverse: Any,
        link: Any,
    ) -> None:
        """Plan a 1:N / M:N traverse as a follow-up query (N+1 execution).

        The base query gets an internal key column; the executor runs one
        follow-up query per deferred link (``WHERE <fk> IN (base keys)``)
        and attaches the linked objects as a list under the link name.
        """
        target_ot = self.tbox.object_types[link.target]
        target_table = self.table_for(target_ot.source)
        target_key = self.col(target_table, target_ot.key or "id")

        t_props = list(traverse.project) if traverse.project is not None else self._default_props(target_ot)
        selected = []
        names = []
        for prop in t_props:
            col, ptype = self.projection_expr(prop, target_ot, target_table, link.target)
            selected.append(col)
            names.append(prop)

        keys_param = sa.bindparam("keys", expanding=True)
        source = link.source
        if source.via is not None:  # 1:N: the FK lives on the target's table
            group_key = self.col(target_table, source.via)
            stmt: sa.Select = sa.select(group_key, *selected).select_from(target_table)
            stmt = stmt.where(group_key.in_(keys_param))
        else:  # M:N through a join table
            join_table = self.table_for(source.join_table)
            group_key = self.col(join_table, source.left)
            stmt = sa.select(group_key, *selected).select_from(target_table)
            stmt = stmt.join(
                join_table,
                target_key == self.col(join_table, source.right),
            )
            stmt = stmt.where(group_key.in_(keys_param))

        # ensure the base key is selected for matching: reuse it when already
        # projected, otherwise synthesize an internal column
        self.ensure_key_column(base_ot, base_table)

        self.traverse_plans.append(
            TraversePlan(
                link_name=traverse.link,
                cardinality=link.cardinality,
                statement=stmt,
                output_names=names,
            )
        )

    def ensure_key_column(self, ot: ObjectType, table: sa.FromClause) -> None:
        """Select the base instance key, as an internal column when needed.

        Used by N+1 traverses (row matching) and by row-level attribution
        refs (answer grounding). Reuses a user-projected key column when
        present; otherwise appends an internal key column that the executor
        strips from visible results.
        """
        key_name = ot.key or "id"
        if self.key_path is None:
            self.key_path = key_name
            if not any(c.path == key_name and not c.internal for c in self.output):
                self.output.append(OutputColumn(key_name, "key", internal=True))
                self.select_columns.append(self.key_col(ot, table))

    # -- finish ---------------------------------------------------------

    def finish(self, query: Query, include_refs: bool = False) -> CompiledQuery:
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

        effective_limit = min(query.limit, self._max_rows)
        truncated = query.limit > self._max_rows
        stmt = stmt.limit(effective_limit).offset(query.offset)
        return CompiledQuery(
            stmt,
            self.output,
            truncated,
            effective_limit,
            query.offset,
            traverse_plans=self.traverse_plans,
            key_path=self.key_path,
            include_refs=include_refs,
        )


def build_query(
    tbox: TBox,
    query: Query,
    include_refs: bool = False,
    max_depth: Optional[int] = None,
    max_rows: Optional[int] = None,
) -> CompiledQuery:
    """Compile a DSL query into a CompiledQuery (SQL + output column map)."""
    base_ot = tbox.object_types.get(query.select)
    if base_ot is None:
        raise QueryError("unknown_concept", f"unknown object type {query.select!r}")

    builder = _Builder(tbox, max_depth=max_depth, max_rows=max_rows)
    builder.nodes[()] = (query.select, base_ot, builder.table_for(base_ot.source))

    if max_depth is None:
        from ..config import DEFAULT_CONFIG

        max_depth = DEFAULT_CONFIG.query.max_depth

    for path, cond in query.where.items():
        builder.where.append(builder.filter_condition(path, cond))

    if query.group_by or query.aggregate:
        return builder.finish_aggregate(query, include_refs=include_refs)

    builder.add_projection(query)

    joins = len(builder.nodes) - 1
    if joins > max_depth:
        raise QueryError(
            "query_too_expensive",
            f"query uses {joins} joins, exceeding the limit of {max_depth}",
        )

    if include_refs:
        # row-level attribution needs the instance key even when not projected
        builder.ensure_key_column(base_ot, builder.nodes[()][2])

    return builder.finish(query, include_refs=include_refs)


def resolve_path(tbox: TBox, select: str, path: str) -> ResolvedPath:
    """Resolve a dotted path to SQL for ad-hoc lookups (e.g. property_values).

    Returns the base table, joins, column expression, property type, and the
    source form ("column" | "jsonpath" | "expression" | "key").
    """
    base_ot = tbox.object_types.get(select)
    if base_ot is None:
        raise QueryError("unknown_concept", f"unknown object type {select!r}")
    builder = _Builder(tbox)
    builder.nodes[()] = (select, base_ot, builder.table_for(base_ot.source))

    segments = path.split(".")
    chain: tuple[str, ...] = ()
    for seg in segments[:-1]:
        chain = chain + (seg,)
        builder.node(chain)
    name, ot, table = builder.node(chain)
    leaf = segments[-1]
    if leaf in ot.links:
        raise QueryError(
            "validation_error",
            f"cannot use link {leaf!r} directly; use {path}.<property> instead",
        )
    if leaf in ot.properties:
        prop = ot.properties[leaf]
        source = prop.source or leaf
        if _SIMPLE_IDENT_RE.match(source):
            form = "column"
        elif _JSONPATH_RE.match(source):
            form = "jsonpath"
        else:
            form = "expression"
        expr, ptype = builder.prop_expr(leaf, ot, table, name)
    elif leaf == (ot.key or "id"):
        expr, ptype = builder.key_col(ot, table), "key"
        form = "key"
    else:
        raise QueryError(
            "unknown_concept", f"property {leaf!r} not found on object type {name!r}"
        )
    return ResolvedPath(
        base_table=builder.nodes[()][2],
        joins=builder.joins,
        expr=expr,
        ptype=ptype,
        source_form=form,
    )
