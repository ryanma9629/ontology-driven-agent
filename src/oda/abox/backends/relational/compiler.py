"""Compile query_abox DSL queries into relational SQLAlchemy SELECTs (SPEC §6).

The compiler is mapping-only: it needs no database connection. It resolves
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
- Instance identity: ordered key Properties in v2, or the legacy scalar
  ``key`` (defaulting to ``id``) in v1.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

import sqlalchemy as sa

from ....tbox.model import ObjectType, TBox
from ...query.dsl import Query, group_by_key
from ...query.errors import QueryError
from ...query.validation import validate_query_semantics

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$")
_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JSONPATH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*)$")
_SQL_IDENT_TOKEN_RE = re.compile(r"\b[A-Za-z_][A-Za-z0-9_]*\b")

_NUMERIC_TYPES = {"int", "float", "decimal"}
_SQL_KEYWORDS = {
    "AND",
    "AS",
    "BIGINT",
    "BOOLEAN",
    "BETWEEN",
    "CASE",
    "CURRENT_DATE",
    "CURRENT_TIME",
    "CURRENT_TIMESTAMP",
    "DATE",
    "DECIMAL",
    "DOUBLE",
    "ELSE",
    "END",
    "FALSE",
    "IN",
    "INTEGER",
    "INTERVAL",
    "IS",
    "LIKE",
    "NUMERIC",
    "NOT",
    "NULL",
    "OR",
    "TEXT",
    "THEN",
    "TIME",
    "TIMESTAMP",
    "TRUE",
    "VARCHAR",
    "WHEN",
}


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
    base_paths: list[str]
    group_key_count: int
    max_rows: int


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
    key_paths: list[str] = field(default_factory=list)  # ordered base identity properties
    include_refs: bool = False  # row-level attribution refs requested (answer grounding)
    max_response_bytes: int | None = None

    @property
    def key_path(self) -> Optional[str]:
        """Legacy scalar-key accessor retained for v1 callers."""
        return self.key_paths[0] if len(self.key_paths) == 1 else None


class _Builder:
    def __init__(
        self,
        tbox: TBox,
        max_depth: Optional[int] = None,
        max_rows: Optional[int] = None,
        max_projection_columns: Optional[int] = None,
        max_deferred_traverse_rows: Optional[int] = None,
        max_response_bytes: Optional[int] = None,
    ) -> None:
        from ....runtime.config import DEFAULT_CONFIG

        qc = DEFAULT_CONFIG.query
        self.tbox = tbox
        self.nodes: dict[tuple[str, ...], tuple[str, ObjectType, sa.FromClause]] = {}
        self.joins: list[tuple[sa.FromClause, Any]] = []
        self.where: list[Any] = []
        self.output: list[OutputColumn] = []
        self.select_columns: list[Any] = []
        self._projected_columns = 0
        self.traverse_plans: list[TraversePlan] = []
        self.key_paths: list[str] = []
        self._table_uses: dict[str, int] = {}
        self._max_depth = qc.max_depth if max_depth is None else max_depth
        self._max_rows = qc.max_rows if max_rows is None else max_rows
        self._max_projection_columns = (
            qc.max_projection_columns
            if max_projection_columns is None
            else max_projection_columns
        )
        self._max_deferred_traverse_rows = (
            qc.max_deferred_traverse_rows
            if max_deferred_traverse_rows is None
            else max_deferred_traverse_rows
        )
        self._max_response_bytes = (
            qc.max_response_bytes if max_response_bytes is None else max_response_bytes
        )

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
        parts = source.split(".", 1)
        if len(parts) == 2:
            schema, table_name = parts
            table = sa.table(table_name, schema=schema)
        else:
            table = sa.table(source)
        if uses == 1:
            return table
        return table.alias(f"{source.replace('.', '_')}_{uses - 1}")

    def col(self, table: sa.FromClause, name: str) -> sa.ColumnElement:
        """A column reference prefixed by the table's (or alias's) name."""
        return sa.literal_column(f"{table.name}.{name}")

    def key_columns(self, ot: ObjectType, table: sa.FromClause) -> list[Any]:
        """Resolve every identity part to its physical SQL expression."""
        columns: list[Any] = []
        for part in ot.key_parts:
            if part in ot.properties:
                columns.append(self.prop_expr(part, ot, table, "<key>")[0])
                continue
            if not _SIMPLE_IDENT_RE.match(part):
                raise QueryError("validation_error", f"key part {part!r} must be a column name")
            columns.append(self.col(table, part))
        return columns

    def key_col(self, ot: ObjectType, table: sa.FromClause) -> Any:
        """Return a scalar key for legacy forms that cannot express tuples."""
        columns = self.key_columns(ot, table)
        if len(columns) != 1:
            raise QueryError(
                "validation_error",
                "this legacy link form requires Object Types with single-part keys; use source.pairs",
            )
        return columns[0]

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
                budget="max_depth",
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
        source = link.source
        if source.pairs is not None:
            predicates = []
            for pair in source.pairs:
                src_col, _ = self.prop_expr(pair.source_property, src_ot, src_table, "<link>")
                dst_col, _ = self.prop_expr(pair.target_property, dst_ot, dst_table, "<link>")
                predicates.append(src_col == dst_col)
            return [(dst_table, sa.and_(*predicates))]
        if source.join_table is not None:
            join_table = self.table_for(source.join_table)
            if isinstance(source.left, list):
                src_keys = self.key_columns(src_ot, src_table)
                dst_keys = self.key_columns(dst_ot, dst_table)
                if len(src_keys) != len(source.left) or len(dst_keys) != len(source.right):
                    raise QueryError(
                        "validation_error",
                        "composite join_table columns must match the corresponding Object Type key parts",
                    )
                src_join = sa.and_(*(
                    key == self.col(join_table, column)
                    for key, column in zip(src_keys, source.left)
                ))
                dst_join = sa.and_(*(
                    self.col(join_table, column) == key
                    for column, key in zip(source.right, dst_keys)
                ))
                return [(join_table, src_join), (dst_table, dst_join)]
            src_key = self.key_col(src_ot, src_table)
            dst_key = self.key_col(dst_ot, dst_table)
            return [
                (join_table, src_key == self.col(join_table, source.left)),
                (dst_table, self.col(join_table, source.right) == dst_key),
            ]
        if source.condition is not None:
            text = source.condition.replace("{self}", src_table.name).replace("{target}", dst_table.name)
            return [(dst_table, sa.text(text))]
        src_key = self.key_col(src_ot, src_table)
        dst_key = self.key_col(dst_ot, dst_table)
        if source.via is not None:
            if link.cardinality in ("1:1", "N:1"):
                # the FK lives on the source side
                return [(dst_table, self.col(src_table, source.via) == dst_key)]
            # "1:N": the FK lives on the target side
            return [(dst_table, src_key == self.col(dst_table, source.via))]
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
            col = sa.literal_column(f"({self._qualify_expression_source(source, ot, table)})")
        return col, prop.type

    def _qualify_expression_source(self, source: str, ot: ObjectType, table: sa.FromClause) -> str:
        """Qualify declared property expressions with the current table/alias.

        T-Box expression sources are a small escape hatch for derived
        properties, e.g. ``first_name || ' ' || last_name``. Once the query
        joins another table with the same physical columns, bare identifiers
        become ambiguous. This rewrites identifiers that are known columns of
        the current Object Type while leaving string literals, SQL keywords,
        already-qualified names, and function names unchanged.
        """
        source_columns = self._source_columns(ot)
        if not source_columns:
            return source

        def qualify_part(part: str) -> str:
            def replace(match: re.Match[str]) -> str:
                token = match.group(0)
                if token.upper() in _SQL_KEYWORDS:
                    return token
                start, end = match.span()
                if start > 0 and part[start - 1] in {".", '"', ":"}:
                    return token
                if end < len(part) and part[end] == ".":
                    return token
                cursor = end
                while cursor < len(part) and part[cursor].isspace():
                    cursor += 1
                if cursor < len(part) and part[cursor] == "(":
                    return token
                column = source_columns.get(token)
                if column is None:
                    return token
                return f"{table.name}.{column}"

            return _SQL_IDENT_TOKEN_RE.sub(replace, part)

        chunks: list[str] = []
        start = 0
        cursor = 0
        while cursor < len(source):
            if source[cursor] != "'":
                cursor += 1
                continue
            chunks.append(qualify_part(source[start:cursor]))
            literal_start = cursor
            cursor += 1
            while cursor < len(source):
                if source[cursor] == "'":
                    cursor += 1
                    if cursor < len(source) and source[cursor] == "'":
                        cursor += 1
                        continue
                    break
                cursor += 1
            chunks.append(source[literal_start:cursor])
            start = cursor
        chunks.append(qualify_part(source[start:]))
        return "".join(chunks)

    def _source_columns(self, ot: ObjectType) -> dict[str, str]:
        """Map T-Box property names and simple physical sources to columns."""
        columns: dict[str, str] = {}
        for prop_name, prop in ot.properties.items():
            prop_source = prop.source or prop_name
            if _SIMPLE_IDENT_RE.match(prop_source):
                columns[prop_name] = prop_source
                columns[prop_source] = prop_source
            else:
                # A raw expression may reference the physical column that has
                # a different name from the exposed Property, e.g.
                # ``to_date(dt, 'YYYYMMDD')`` for ``data_date``. Register its
                # identifier tokens as candidate physical columns; the
                # expression rewriter below still leaves SQL functions,
                # literals, keywords, casts, and already-qualified tokens
                # untouched.
                columns.setdefault(prop_name, prop_name)
                for token in _SQL_IDENT_TOKEN_RE.findall(prop_source):
                    if token.upper() not in _SQL_KEYWORDS:
                        columns.setdefault(token, token)
        for part in ot.key_parts:
            if _SIMPLE_IDENT_RE.match(part):
                columns.setdefault(part, part)
        return columns

    def projection_expr(self, name: str, ot: ObjectType, table: sa.FromClause, ot_name: str) -> tuple[Any, str]:
        """Resolve a projected name: a declared property, or the key column."""
        if name in ot.properties:
            return self.prop_expr(name, ot, table, ot_name)
        if name in ot.key_parts:
            return self.key_col(ot, table), "key"
        raise QueryError(
            "unknown_concept", f"property {name!r} not found on object type {ot_name!r}"
        )

    def _checked(self, value: Any, ptype: str, path: str, op: str) -> Any:
        if ptype in _NUMERIC_TYPES:
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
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
        elif ptype == "date":
            if isinstance(value, datetime):
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: operator {op} expects an ISO-8601 date for 'date' property",
                )
            if isinstance(value, date):
                return value
            if isinstance(value, str):
                try:
                    return date.fromisoformat(value)
                except ValueError:
                    pass
            raise QueryError(
                "validation_error",
                f"filter {path!r}: operator {op} expects an ISO-8601 date for 'date' property",
            )
        elif ptype == "datetime":
            if isinstance(value, datetime):
                parsed = value
            elif isinstance(value, str):
                try:
                    parsed = datetime.fromisoformat(value)
                except ValueError:
                    parsed = None
            else:
                parsed = None
            if parsed is None or parsed.tzinfo is not None:
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: operator {op} expects a timezone-free ISO-8601 datetime for 'datetime' property",
                )
            return parsed
        elif ptype == "time":
            if isinstance(value, time):
                parsed = value
            elif isinstance(value, str):
                try:
                    parsed = time.fromisoformat(value)
                except ValueError:
                    parsed = None
            else:
                parsed = None
            if parsed is None or parsed.tzinfo is not None:
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: operator {op} expects a timezone-free ISO-8601 time for 'time' property",
                )
            return parsed
        return value

    def value_condition(self, col: Any, ptype: str, path: str, cond: Any) -> Any:
        if not isinstance(cond, (dict, list)):
            return col == self._checked(cond, ptype, path, "$eq")
        if isinstance(cond, list):
            return col.in_([self._checked(item, ptype, path, "$in") for item in cond])
        parts: list[Any] = []
        for op, value in cond.items():
            if op == "$is_null":
                parts.append(col.is_(None) if value else col.is_not(None))
            elif op == "$not_null":
                parts.append(col.is_not(None) if value else col.is_(None))
            elif op in {"$exists", "$empty"}:
                raise QueryError(
                    "validation_error",
                    f"filter {path!r}: {op} can only be used on a relationship link",
                )
            elif op == "$in":
                parts.append(col.in_([self._checked(item, ptype, path, op) for item in value]))
            elif op == "$not_in":
                parts.append(col.not_in([self._checked(item, ptype, path, op) for item in value]))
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
        if leaf in ot.key_parts:
            # the instance key is always addressable
            return self.key_col(ot, table), "key"
        raise QueryError(
            "unknown_concept", f"property {leaf!r} not found on object type {name!r}"
        )

    def filter_condition(self, path: str, cond: Any) -> Any:
        relationship = self._relationship_condition(path, cond)
        if relationship is not None:
            return relationship
        col, ptype = self.resolve_path_expr(path)
        return self.value_condition(col, ptype, path, cond)

    def _relationship_condition(self, path: str, cond: Any) -> Any | None:
        if not isinstance(cond, dict):
            return None
        relationship_ops = {"$exists", "$empty"} & set(cond)
        if not relationship_ops:
            return None
        if len(cond) != 1:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: relationship filters accept exactly one of $exists/$empty",
            )
        op = next(iter(relationship_ops))
        expected = bool(cond[op])
        segments = path.split(".")
        chain: tuple[str, ...] = ()
        for seg in segments[:-1]:
            chain = chain + (seg,)
            self.node(chain)
        parent_name, parent_ot, parent_table = self.node(chain)
        link_name = segments[-1]
        link = parent_ot.links.get(link_name)
        if link is None:
            raise QueryError(
                "validation_error",
                f"filter {path!r}: {op} can only be used on a relationship link",
            )
        exists_expr = self._link_exists_expr(link, parent_ot, parent_table)
        if op == "$exists":
            return exists_expr if expected else sa.not_(exists_expr)
        return sa.not_(exists_expr) if expected else exists_expr

    def _link_exists_expr(self, link: Any, src_ot: ObjectType, src_table: sa.FromClause) -> Any:
        dst_ot = self.tbox.object_types.get(link.target)
        if dst_ot is None:
            raise QueryError("unknown_concept", f"link targets unknown object type {link.target!r}")
        dst_table = self.table_for(dst_ot.source)
        source = link.source
        if source.pairs is not None:
            predicates = []
            for pair in source.pairs:
                src_col, _ = self.prop_expr(pair.source_property, src_ot, src_table, "<link>")
                dst_col, _ = self.prop_expr(pair.target_property, dst_ot, dst_table, "<link>")
                predicates.append(src_col == dst_col)
            stmt = sa.select(sa.literal(1)).select_from(dst_table).where(sa.and_(*predicates))
            return sa.exists(stmt)
        if source.join_table is not None:
            join_table = self.table_for(source.join_table)
            src_keys = self.key_columns(src_ot, src_table)
            dst_keys = self.key_columns(dst_ot, dst_table)
            if isinstance(source.left, list):
                if len(src_keys) != len(source.left) or len(dst_keys) != len(source.right):
                    raise QueryError(
                        "validation_error",
                        "composite join_table columns must match the corresponding Object Type key parts",
                    )
                src_predicate = sa.and_(*(
                    key == self.col(join_table, column)
                    for key, column in zip(src_keys, source.left)
                ))
                dst_predicate = sa.and_(*(
                    self.col(join_table, column) == key
                    for column, key in zip(source.right, dst_keys)
                ))
            else:
                src_predicate = src_keys[0] == self.col(join_table, source.left)
                dst_predicate = self.col(join_table, source.right) == dst_keys[0]
            stmt = (
                sa.select(sa.literal(1))
                .select_from(join_table)
                .join(dst_table, dst_predicate)
                .where(src_predicate)
            )
            return sa.exists(stmt)
        if source.condition is not None:
            text = source.condition.replace("{self}", src_table.name).replace("{target}", dst_table.name)
            stmt = sa.select(sa.literal(1)).select_from(dst_table).where(sa.text(text))
            return sa.exists(stmt)
        src_key = self.key_col(src_ot, src_table)
        dst_key = self.key_col(dst_ot, dst_table)
        if source.via is not None:
            if link.cardinality in ("1:1", "N:1"):
                predicate = self.col(src_table, source.via) == dst_key
            else:
                predicate = src_key == self.col(dst_table, source.via)
            stmt = sa.select(sa.literal(1)).select_from(dst_table).where(predicate)
            return sa.exists(stmt)
        raise QueryError("validation_error", "link has no usable source")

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

    def _group_expr(self, item: Any) -> tuple[Any, str, str]:
        if isinstance(item, str):
            expr, ptype = self.resolve_path_expr(item)
            return expr, item, ptype
        bucket = item.date_bucket
        expr, ptype = self.resolve_path_expr(bucket.property)
        if ptype not in {"date", "datetime"}:
            raise QueryError(
                "validation_error",
                f"date_bucket property {bucket.property!r} must be date or datetime, got {ptype!r}",
            )
        return sa.func.date_trunc(bucket.grain, expr), bucket.alias, "datetime"

    # -- comparison -----------------------------------------------------

    def _compare_exprs_between(self, query: Query) -> tuple[list[tuple[Any, str, str]], dict[str, tuple[Any, str]]]:
        spec = query.compare
        entity_expr, entity_type = self.resolve_path_expr(spec.entity)
        time_expr, time_type = self.resolve_path_expr(spec.time)
        metric_expr, metric_type = self.resolve_path_expr(spec.metric)
        if time_type not in {"date", "datetime"}:
            raise QueryError(
                "validation_error",
                f"compare time {spec.time!r} must be date or datetime, got {time_type!r}",
            )
        if metric_type not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"compare metric {spec.metric!r} must be numeric, got {metric_type!r}",
            )

        start_value = self._checked(spec.from_, time_type, spec.time, "$eq")
        end_value = self._checked(spec.to, time_type, spec.time, "$eq")
        self.where.append(time_expr.in_([start_value, end_value]))

        start_expr = sa.func.max(metric_expr).filter(time_expr == start_value)
        end_expr = sa.func.max(metric_expr).filter(time_expr == end_value)
        delta_expr = end_expr - start_expr
        columns: list[tuple[Any, str, str]] = [
            (entity_expr, spec.entity, entity_type),
            (start_expr, spec.start_alias, "decimal"),
            (end_expr, spec.end_alias, "decimal"),
            (delta_expr, spec.delta_alias, "decimal"),
        ]
        aliases: dict[str, tuple[Any, str]] = {
            spec.entity: (entity_expr, entity_type),
            spec.start_alias: (start_expr, "decimal"),
            spec.end_alias: (end_expr, "decimal"),
            spec.delta_alias: (delta_expr, "decimal"),
        }
        if spec.delta_rate_alias is not None:
            delta_rate_expr = delta_expr / sa.func.nullif(start_expr, 0)
            columns.append((delta_rate_expr, spec.delta_rate_alias, "decimal"))
            aliases[spec.delta_rate_alias] = (delta_rate_expr, "decimal")
        return columns, aliases

    def _compare_exprs_previous_period(
        self, query: Query, base_table: sa.FromClause
    ) -> tuple[sa.Select, list[tuple[Any, str, str]], dict[str, tuple[Any, str]]]:
        spec = query.compare
        entity_expr, entity_type = self.resolve_path_expr(spec.entity)
        time_expr, time_type = self.resolve_path_expr(spec.time)
        metric_expr, metric_type = self.resolve_path_expr(spec.metric)
        if time_type not in {"date", "datetime"}:
            raise QueryError(
                "validation_error",
                f"compare time {spec.time!r} must be date or datetime, got {time_type!r}",
            )
        if metric_type not in _NUMERIC_TYPES:
            raise QueryError(
                "validation_error",
                f"compare metric {spec.metric!r} must be numeric, got {metric_type!r}",
            )

        previous_expr = sa.func.lag(metric_expr).over(
            partition_by=entity_expr,
            order_by=time_expr,
        )
        inner: sa.Select = sa.select(
            entity_expr.label("__entity"),
            time_expr.label("__time"),
            metric_expr.label("__current"),
            previous_expr.label("__previous"),
        ).select_from(base_table)
        for target, condition in self.joins:
            inner = inner.join(target, condition)
        if self.where:
            inner = inner.where(sa.and_(*self.where))
        sub = inner.subquery()

        entity_col = sub.c["__entity"]
        time_col = sub.c["__time"]
        current_col = sub.c["__current"]
        previous_col = sub.c["__previous"]
        delta_expr = current_col - previous_col
        columns: list[tuple[Any, str, str]] = [
            (entity_col, spec.entity, entity_type),
            (time_col, spec.time, time_type),
            (previous_col, spec.previous_alias, "decimal"),
            (current_col, spec.current_alias, "decimal"),
            (delta_expr, spec.delta_alias, "decimal"),
        ]
        aliases: dict[str, tuple[Any, str]] = {
            spec.entity: (entity_col, entity_type),
            spec.time: (time_col, time_type),
            spec.previous_alias: (previous_col, "decimal"),
            spec.current_alias: (current_col, "decimal"),
            spec.delta_alias: (delta_expr, "decimal"),
        }
        if spec.delta_rate_alias is not None:
            delta_rate_expr = delta_expr / sa.func.nullif(previous_col, 0)
            columns.append((delta_rate_expr, spec.delta_rate_alias, "decimal"))
            aliases[spec.delta_rate_alias] = (delta_rate_expr, "decimal")
        return sub, columns, aliases

    def finish_compare(self, query: Query, include_refs: bool = False) -> CompiledQuery:
        name, ot, table = self.node(())
        effective_limit = min(query.limit, self._max_rows)
        truncated = query.limit > self._max_rows
        spec = query.compare

        if spec.mode == "between":
            columns, aliases = self._compare_exprs_between(query)
            output = [OutputColumn(path, ptype) for _, path, ptype in columns]
            stmt: sa.Select = sa.select(
                *[expr.label(f"o{i}") for i, (expr, _, _) in enumerate(columns)]
            ).select_from(table)
            for target, condition in self.joins:
                stmt = stmt.join(target, condition)
            if self.where:
                stmt = stmt.where(sa.and_(*self.where))
            entity_expr = columns[0][0]
            stmt = stmt.group_by(entity_expr)
            having = [
                self.value_condition(aliases[key][0], aliases[key][1], key, cond)
                for key, cond in query.where_compare.items()
            ]
            if having:
                stmt = stmt.having(sa.and_(*having))
            for order in query.order_by:
                target = aliases.get(order.property)
                if target is None:
                    raise QueryError(
                        "validation_error",
                        f"order_by {order.property!r} must be a compare output alias or entity/time path",
                    )
                stmt = stmt.order_by(target[0].desc() if order.direction == "desc" else target[0].asc())
            stmt = stmt.limit(effective_limit).offset(query.offset)
            return CompiledQuery(
                stmt, output, truncated, effective_limit, query.offset, flat=True,
                include_refs=include_refs, max_response_bytes=self._max_response_bytes,
            )

        sub, columns, aliases = self._compare_exprs_previous_period(query, table)
        output = [OutputColumn(path, ptype) for _, path, ptype in columns]
        stmt = sa.select(
            *[expr.label(f"o{i}") for i, (expr, _, _) in enumerate(columns)]
        ).select_from(sub)
        stmt = stmt.where(sub.c["__previous"].is_not(None))
        for key, cond in query.where_compare.items():
            stmt = stmt.where(self.value_condition(aliases[key][0], aliases[key][1], key, cond))
        for order in query.order_by:
            target = aliases.get(order.property)
            if target is None:
                raise QueryError(
                    "validation_error",
                    f"order_by {order.property!r} must be a compare output alias or entity/time path",
                )
            stmt = stmt.order_by(target[0].desc() if order.direction == "desc" else target[0].asc())
        stmt = stmt.limit(effective_limit).offset(query.offset)
        return CompiledQuery(
            stmt, output, truncated, effective_limit, query.offset, flat=True,
            include_refs=include_refs, max_response_bytes=self._max_response_bytes,
        )

    def finish_aggregate(self, query: Query, include_refs: bool = False) -> CompiledQuery:
        name, ot, table = self.node(())
        group: list[tuple[Any, str, str]] = [self._group_expr(item) for item in query.group_by]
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
                budget="max_depth",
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
            include_refs=include_refs, max_response_bytes=self._max_response_bytes,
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
            include_refs=include_refs, max_response_bytes=self._max_response_bytes,
        )

    # -- projection -----------------------------------------------------

    def _default_props(self, ot: ObjectType) -> list[str]:
        props = list(ot.properties)
        missing_key_parts = [part for part in ot.key_parts if part not in props]
        if missing_key_parts:
            props = [*missing_key_parts, *props]
        return props

    def add_projection(self, query: Query) -> None:
        name, ot, table = self.node(())
        props = list(query.project) if query.project is not None else self._default_props(ot)
        for prop in props:
            col, ptype = self.projection_expr(prop, ot, table, name)
            self.output.append(OutputColumn(prop, ptype))
            self.select_columns.append(col)
            self._projected_columns += 1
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
                self._projected_columns += 1
        self._check_projection_budget()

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
        t_props = list(traverse.project) if traverse.project is not None else self._default_props(target_ot)
        selected = []
        names = []
        for prop in t_props:
            col, ptype = self.projection_expr(prop, target_ot, target_table, link.target)
            selected.append(col)
            names.append(prop)
            self._projected_columns += 1

        keys_param = sa.bindparam("keys", expanding=True)
        source = link.source
        if source.pairs is not None:
            base_paths = [pair.source_property for pair in source.pairs]
            base_columns = [
                self.prop_expr(pair.source_property, base_ot, base_table, base_name)[0]
                for pair in source.pairs
            ]
            group_columns = [
                self.prop_expr(pair.target_property, target_ot, target_table, link.target)[0]
                for pair in source.pairs
            ]
            stmt = sa.select(*group_columns, *selected).select_from(target_table)
        elif source.via is not None:  # legacy 1:N: the FK lives on the target side
            base_paths = list(base_ot.key_parts)
            base_columns = self.key_columns(base_ot, base_table)
            group_columns = [self.col(target_table, source.via)]
            stmt = sa.select(*group_columns, *selected).select_from(target_table)
        elif source.join_table is not None:  # M:N through a join table
            join_table = self.table_for(source.join_table)
            base_paths = list(base_ot.key_parts)
            base_columns = self.key_columns(base_ot, base_table)
            target_keys = self.key_columns(target_ot, target_table)
            if isinstance(source.left, list):
                if len(base_columns) != len(source.left) or len(target_keys) != len(source.right):
                    raise QueryError(
                        "validation_error",
                        "composite join_table columns must match the corresponding Object Type key parts",
                    )
                group_columns = [self.col(join_table, column) for column in source.left]
                join_condition = sa.and_(*(
                    key == self.col(join_table, column)
                    for key, column in zip(target_keys, source.right)
                ))
            else:
                group_columns = [self.col(join_table, source.left)]
                join_condition = target_keys[0] == self.col(join_table, source.right)
            stmt = sa.select(*group_columns, *selected).select_from(target_table)
            stmt = stmt.join(join_table, join_condition)
        else:  # unreachable: LinkSource validates one source form
            raise QueryError("validation_error", "link has no usable source")

        if len(group_columns) == 1:
            stmt = stmt.where(group_columns[0].in_(keys_param))
        else:
            stmt = stmt.where(sa.tuple_(*group_columns).in_(keys_param))

        self.ensure_base_columns(base_paths, base_columns)
        self.ensure_key_columns(base_ot, base_table)

        self.traverse_plans.append(
            TraversePlan(
                link_name=traverse.link,
                cardinality=link.cardinality,
                statement=stmt,
                output_names=names,
                base_paths=base_paths,
                group_key_count=len(group_columns),
                max_rows=self._max_deferred_traverse_rows,
            )
        )

    def _check_projection_budget(self) -> None:
        if self._projected_columns > self._max_projection_columns:
            raise QueryError(
                "query_too_expensive",
                f"query projects {self._projected_columns} columns, exceeding the limit of {self._max_projection_columns}",
                budget="max_projection_columns",
            )

    def ensure_base_columns(self, paths: list[str], columns: list[Any]) -> None:
        """Select base matching columns, adding internal projections as needed."""
        for path, column in zip(paths, columns):
            if not any(c.path == path for c in self.output):
                self.output.append(OutputColumn(path, "key", internal=True))
                self.select_columns.append(column)

    def ensure_key_columns(self, ot: ObjectType, table: sa.FromClause) -> None:
        """Select every base instance key part for refs and legacy traversal.

        Used by N+1 traverses (row matching) and by row-level attribution
        refs (answer grounding). Reuses a user-projected key column when
        present; otherwise appends an internal key column that the executor
        strips from visible results.
        """
        if not self.key_paths:
            self.key_paths = list(ot.key_parts)
        self.ensure_base_columns(self.key_paths, self.key_columns(ot, table))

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
            key_paths=self.key_paths,
            include_refs=include_refs,
            max_response_bytes=self._max_response_bytes,
        )


def build_query(
    tbox: TBox,
    query: Query,
    include_refs: bool = False,
    max_depth: Optional[int] = None,
    max_rows: Optional[int] = None,
    max_offset: Optional[int] = None,
    max_projection_columns: Optional[int] = None,
    max_traverse_links: Optional[int] = None,
    max_deferred_traverse_rows: Optional[int] = None,
    max_response_bytes: Optional[int] = None,
) -> CompiledQuery:
    """Compile a DSL query into a CompiledQuery (SQL + output column map)."""
    validate_query_semantics(tbox, query)
    base_ot = tbox.object_types.get(query.select)
    if base_ot is None:
        raise QueryError("unknown_concept", f"unknown object type {query.select!r}")

    from ....runtime.config import DEFAULT_CONFIG

    qc = DEFAULT_CONFIG.query
    max_offset = qc.max_offset if max_offset is None else max_offset
    max_traverse_links = qc.max_traverse_links if max_traverse_links is None else max_traverse_links
    if query.offset > max_offset:
        raise QueryError(
            "query_too_expensive",
            f"query offset {query.offset} exceeds the limit of {max_offset}",
            budget="max_offset",
        )
    if len(query.traverse) > max_traverse_links:
        raise QueryError(
            "query_too_expensive",
            f"query traverses {len(query.traverse)} links, exceeding the limit of {max_traverse_links}",
            budget="max_traverse_links",
        )

    builder = _Builder(
        tbox,
        max_depth=max_depth,
        max_rows=max_rows,
        max_projection_columns=max_projection_columns,
        max_deferred_traverse_rows=max_deferred_traverse_rows,
        max_response_bytes=max_response_bytes,
    )
    builder.nodes[()] = (query.select, base_ot, builder.table_for(base_ot.source))

    if max_depth is None:
        max_depth = DEFAULT_CONFIG.query.max_depth

    for path, cond in query.where.items():
        builder.where.append(builder.filter_condition(path, cond))

    if query.compare is not None:
        compiled = builder.finish_compare(query, include_refs=include_refs)
        visible = len(compiled.output_columns)
        if visible > builder._max_projection_columns:
            raise QueryError(
                "query_too_expensive",
                f"query projects {visible} columns, exceeding the limit of {builder._max_projection_columns}",
                budget="max_projection_columns",
            )
        return compiled

    if query.group_by or query.aggregate:
        compiled = builder.finish_aggregate(query, include_refs=include_refs)
        visible = len(compiled.output_columns)
        if visible > builder._max_projection_columns:
            raise QueryError(
                "query_too_expensive",
                f"query projects {visible} columns, exceeding the limit of {builder._max_projection_columns}",
                budget="max_projection_columns",
            )
        return compiled

    builder.add_projection(query)

    joins = len(builder.nodes) - 1
    if joins > max_depth:
        raise QueryError(
            "query_too_expensive",
            f"query uses {joins} joins, exceeding the limit of {max_depth}",
            budget="max_depth",
        )

    if include_refs:
        # row-level attribution needs the instance key even when not projected
        builder.ensure_key_columns(base_ot, builder.nodes[()][2])

    return builder.finish(query, include_refs=include_refs)


def resolve_path(tbox: TBox, select: str, path: str) -> ResolvedPath:
    """Resolve a dotted path to SQL for ad-hoc lookups (e.g. profile_property_values).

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
    elif leaf in ot.key_parts:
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
