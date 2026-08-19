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


def _shape(row: Any, columns: list[OutputColumn]) -> dict[str, Any]:
    """Turn one result row into a T-Box-named object, nesting dotted paths."""
    obj: dict[str, Any] = {}
    for column, value in zip(columns, row):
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
            keys = [column.path for column in compiled.output_columns]
            items = [dict(zip(keys, row)) for row in rows]
        else:
            items = [_shape(row, compiled.output_columns) for row in rows]
        next_cursor = str(offset + compiled.effective_limit) if truncated else None
        return ExecutedQuery(items, truncated, next_cursor)
