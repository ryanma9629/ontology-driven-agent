"""Execute a relational CompiledQuery and shape results (SPEC §6-§9).

The executor owns pagination and result shaping:

- Truncation uses the limit+1 technique: fetch ``effective_limit + 1``
  rows so ``truncated`` is exact, then drop the extra row.
- ``next_cursor`` is an opaque string (v1: the next offset). Cursor
  pagination simply re-applies the offset; keyset pagination is a later
  optimization.
- Results are shaped into T-Box-named objects: top-level properties are
  flat keys, and inline ``traverse`` output nests under the link name
  (``customer.name`` -> ``item["customer"]["name"]``).

Only 1:1 / N:1 links may be traversed inline (enforced at compile time);
1:N / M:N traversal would multiply rows and break LIMIT semantics.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Optional

import sqlalchemy as sa

from ...query.errors import QueryError
from .compiler import CompiledQuery, OutputColumn


@dataclass
class ExecutedQuery:
    items: list[dict[str, Any]]
    truncated: bool
    next_cursor: Optional[str]
    keys: Optional[list[Any]] = None  # per-item instance keys (row-level refs)
    truncation_reasons: list[str] = field(default_factory=list)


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

            top_level_truncated = len(rows) > compiled.effective_limit
            truncated = top_level_truncated
            reasons: list[str] = ["row_limit"] if top_level_truncated else []
            if top_level_truncated:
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
                items, traverse_reasons = self._attach_traverses(conn, compiled, items, rows)
                if traverse_reasons:
                    truncated = True
                    reasons.extend(traverse_reasons)

            items, kept = self._truncate_response(items, compiled.max_response_bytes)
            response_truncated = kept < len(rows)
            if kept < len(rows):
                rows = rows[:kept]
                truncated = True
                reasons.append("response_bytes")

            keys = None
            if not compiled.flat and compiled.key_paths:
                key_rows = self._values_for_paths(rows, compiled.output_columns, compiled.key_paths)
                keys = [
                    values[0] if len(values) == 1 else dict(zip(compiled.key_paths, values))
                    for values in key_rows
                ]

        next_cursor = (
            str(offset + len(items))
            if (top_level_truncated or response_truncated) and items
            else None
        )
        return ExecutedQuery(items, truncated, next_cursor, keys, reasons)

    @staticmethod
    def _truncate_response(items: list[dict], max_bytes: Optional[int]) -> tuple[list[dict], int]:
        """Keep complete top-level items within the rendered JSON byte budget."""
        if max_bytes is None:
            return items, len(items)
        size = 2  # JSON array brackets
        kept: list[dict] = []
        for item in items:
            encoded = json.dumps(item, default=str, ensure_ascii=False, separators=(",", ":")).encode()
            extra = len(encoded) + (1 if kept else 0)
            if size + extra > max_bytes:
                break
            kept.append(item)
            size += extra
        return kept, len(kept)

    @staticmethod
    def _values_for_paths(
        rows: list[Any], columns: list[OutputColumn], paths: list[str]
    ) -> list[tuple[Any, ...]]:
        indices = [
            next(i for i, column in enumerate(columns) if column.path == path)
            for path in paths
        ]
        return [tuple(row[index] for index in indices) for row in rows]

    def _attach_traverses(
        self,
        conn: sa.Connection,
        compiled: CompiledQuery,
        items: list[dict],
        rows: list[Any],
    ) -> tuple[list[dict], list[str]]:
        """Run one follow-up query per deferred (1:N / M:N) traverse link.

        Each follow-up selects ``[group_key, *projected]`` filtered by
        ``group_key IN (base keys)``; linked objects are grouped by the
        matching base key and attached as a list under the link name.
        """
        reasons: list[str] = []
        for plan in compiled.traverse_plans:
            base_keys = self._values_for_paths(rows, compiled.output_columns, plan.base_paths)
            bind_keys: list[Any] = [key[0] for key in base_keys] if plan.group_key_count == 1 else base_keys
            linked = conn.execute(plan.statement.limit(plan.max_rows + 1), {"keys": bind_keys}).all()
            if len(linked) > plan.max_rows:
                linked = linked[: plan.max_rows]
                reasons.append(f"deferred_traverse_rows:{plan.link_name}")
            groups: dict[tuple[Any, ...], list[dict]] = {}
            for linked_row in linked:
                group_key = tuple(linked_row[: plan.group_key_count])
                obj = dict(zip(plan.output_names, linked_row[plan.group_key_count :]))
                groups.setdefault(group_key, []).append(obj)
            for item, key in zip(items, base_keys):
                item[plan.link_name] = groups.get(key, [])
        return items, reasons
