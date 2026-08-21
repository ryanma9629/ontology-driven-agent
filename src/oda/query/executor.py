"""Execute a CompiledQuery against PostgreSQL and shape results (SPEC §6-§9).

The executor owns pagination and result shaping:

- Truncation uses the limit+1 technique: fetch ``effective_limit + 1``
  rows so ``truncated`` is exact, then drop the extra row.
- ``next_cursor`` is an opaque string (v1: the next offset). Cursor
  pagination simply re-applies the offset; keyset pagination is a later
  optimization.
- Results are shaped into T-Box-named objects: top-level properties are
  flat keys, and inline ``traverse`` output nests under the link name
  (``customer.name`` -> ``item["customer"]["name"]``).

Only 1:1 / N:1 links may be traversed inline (enforced at rewrite time);
1:N / M:N traversal would multiply rows and break LIMIT semantics.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

import sqlalchemy as sa

from .errors import QueryError
from .rewrite import CompiledQuery, OutputColumn


@dataclass
class ExecutedQuery:
    items: list[dict[str, Any]]
    truncated: bool
    next_cursor: Optional[str]
    keys: Optional[list[Any]] = None  # per-item instance keys (row-level refs)


def _shape(row: Any, columns: list[OutputColumn]) -> dict[str, Any]:
    """Turn one result row into a T-Box-named object, nesting dotted paths.

    Internal columns (e.g. the base key for N+1 traverses) are skipped.
    """
    obj: dict[str, Any] = {}
    for column, value in zip(columns, row):
        if column.internal:
            continue
        parts = column.path.split(".")
        node = obj
        for part in parts[:-1]:
            child = node.get(part)
            if not isinstance(child, dict):
                child = {}
                node[part] = child
            node = child
        node[parts[-1]] = value
    return obj


class QueryExecutor:
    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    def execute(self, compiled: CompiledQuery, cursor: Optional[str] = None) -> ExecutedQuery:
        offset = compiled.offset
        if cursor is not None:
            try:
                offset = int(cursor)
            except (TypeError, ValueError):
                raise QueryError("validation_error", f"invalid cursor {cursor!r}") from None
            if offset < 0:
                raise QueryError(
                    "validation_error", f"invalid cursor {cursor!r}: must be non-negative"
                )

        # limit+1 to detect truncation exactly
        stmt = compiled.statement.limit(compiled.effective_limit + 1).offset(offset)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()

            truncated = len(rows) > compiled.effective_limit
            if truncated:
                rows = rows[: compiled.effective_limit]

            if compiled.flat:
                # aggregation results are flat key/value rows (no nesting)
                visible = [
                    (i, c) for i, c in enumerate(compiled.output_columns) if not c.internal
                ]
                items = [{c.path: row[i] for i, c in visible} for row in rows]
            else:
                items = [_shape(row, compiled.output_columns) for row in rows]

            if compiled.traverse_plans and rows:
                items = self._attach_traverses(conn, compiled, items, rows)

            keys = None
            if not compiled.flat and compiled.key_path is not None:
                key_index = next(
                    i
                    for i, c in enumerate(compiled.output_columns)
                    if c.path == compiled.key_path
                )
                keys = [row[key_index] for row in rows]

        next_cursor = str(offset + compiled.effective_limit) if truncated else None
        return ExecutedQuery(items, truncated, next_cursor, keys)

    def _attach_traverses(
        self,
        conn: sa.Connection,
        compiled: CompiledQuery,
        items: list[dict],
        rows: list[Any],
    ) -> list[dict]:
        """Run one follow-up query per deferred (1:N / M:N) traverse link.

        Each follow-up selects ``[group_key, *projected]`` filtered by
        ``group_key IN (base keys)``; linked objects are grouped by the
        matching base key and attached as a list under the link name.
        """
        key_index = next(
            i
            for i, c in enumerate(compiled.output_columns)
            if c.path == compiled.key_path
        )
        base_keys = [row[key_index] for row in rows]

        for plan in compiled.traverse_plans:
            linked = conn.execute(plan.statement, {"keys": base_keys}).all()
            groups: dict[Any, list[dict]] = {}
            for linked_row in linked:
                obj = dict(zip(plan.output_names, linked_row[1:]))
                groups.setdefault(linked_row[0], []).append(obj)
            for item, key in zip(items, base_keys):
                item[plan.link_name] = groups.get(key, [])
        return items
