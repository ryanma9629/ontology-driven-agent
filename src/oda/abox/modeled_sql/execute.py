"""Execute generated physical Modeled SQL with bound values and response caps."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping

import sqlalchemy as sa

from ...errors import OdaError, classify_database_error
from ...runtime.config import QueryConfig
from .catalog import SemanticCatalog
from .rewrite import PhysicalQuery, rewrite_modeled_sql
from .validate import parse_and_validate_modeled_sql


@dataclass(frozen=True)
class ExecutedModeledQuery:
    """Flat public result data; physical mappings never appear in ``items``."""

    items: list[dict[str, Any]]
    truncated: bool
    truncation_reasons: tuple[str, ...]
    keys: list[Any] | None = None


class ModeledSqlExecutor:
    """Run an already generated query through SQLAlchemy named binding only."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    def execute(
        self,
        physical: PhysicalQuery,
        parameters: Mapping[str, object],
        query_config: QueryConfig,
    ) -> ExecutedModeledQuery:
        if physical.effective_limit > query_config.max_rows:
            raise OdaError(
                "validation_error",
                "Modeled SQL physical query exceeds the configured row budget.",
                "Revalidate the query against the active query budget before executing it.",
            )
        try:
            with self._engine.connect() as connection:
                rows = connection.execute(sa.text(physical.sql), dict(parameters)).mappings().all()
        except sa.exc.SQLAlchemyError as exc:
            raise classify_database_error(exc) from None

        reasons: list[str] = []
        if len(rows) > physical.effective_limit:
            rows = rows[: physical.effective_limit]
            reasons.append("row_limit")
        try:
            items = [
                {column.name: row[column.name] for column in physical.output_columns}
                for row in rows
            ]
            keys = _result_keys(rows, physical.key_columns)
        except (KeyError, sa.exc.NoSuchColumnError):
            raise OdaError(
                "query_execution_error",
                "Modeled SQL result shaping failed.",
                "Check the semantic Model and parameter values, then retry the read-only query.",
            ) from None

        items, keys, response_truncated = _truncate_response(
            items,
            keys,
            query_config.max_response_bytes,
        )
        if response_truncated:
            reasons.append("response_bytes")
        return ExecutedModeledQuery(items, bool(reasons), tuple(reasons), keys)


def _truncate_response(
    items: list[dict[str, Any]],
    keys: list[Any] | None,
    max_bytes: int | None,
) -> tuple[list[dict[str, Any]], list[Any] | None, bool]:
    if max_bytes is None:
        return items, keys, False
    empty_keys: list[Any] | None = None if keys is None else []
    empty_payload = {"items": [], "keys": empty_keys}
    empty_encoded = json.dumps(
        empty_payload,
        default=str,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode()
    if len(empty_encoded) > max_bytes:
        raise OdaError(
            "query_execution_error",
            "Modeled SQL response exceeds the configured byte budget.",
            "Increase the response byte budget, then retry the read-only query.",
        )
    kept_count = 0
    for next_count in range(1, len(items) + 1):
        payload = {"items": items[:next_count], "keys": None if keys is None else keys[:next_count]}
        encoded = json.dumps(payload, default=str, ensure_ascii=False, separators=(",", ":")).encode()
        if len(encoded) > max_bytes:
            break
        kept_count = next_count
    return (
        items[:kept_count],
        None if keys is None else keys[:kept_count],
        kept_count != len(items),
    )


def _result_keys(rows: list[Mapping[str, Any]], key_columns: tuple[str, ...]) -> list[Any] | None:
    if not key_columns:
        return None
    if len(key_columns) == 1:
        return [row[key_columns[0]] for row in rows]
    return [dict(zip(key_columns, (row[name] for name in key_columns), strict=True)) for row in rows]


def execute_modeled_sql(
    sql: str,
    parameters: Mapping[str, object],
    catalog: SemanticCatalog,
    engine: sa.Engine,
    query_config: QueryConfig,
) -> ExecutedModeledQuery:
    """Test-only composition helper for parse, validate, rewrite, and execute."""
    validated = parse_and_validate_modeled_sql(sql, parameters, catalog, query_config)
    physical = rewrite_modeled_sql(validated, catalog)
    return ModeledSqlExecutor(engine).execute(physical, validated.bound_parameters, query_config)
