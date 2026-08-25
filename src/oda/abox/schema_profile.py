"""Read-only physical A-Box schema profile for internal UI display.

This module reports database structure only. It does not generate or infer
ontology concepts, and it intentionally avoids business-role heuristics.
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Iterable, Optional

import sqlalchemy as sa
from sqlalchemy.engine import Engine

_SYSTEM_SCHEMAS = {
    "information_schema",
    "pg_catalog",
    "pg_toast",
}


def profile_database_schema(
    engine: Engine,
    *,
    schemas: Optional[list[str]] = None,
    include_views: bool = False,
    sample_limit: int = 5,
    profile_columns: bool = True,
) -> dict:
    """Return a read-only PostgreSQL physical schema profile."""
    sample_limit = max(0, min(int(sample_limit), 20))
    inspector = sa.inspect(engine)
    selected_schemas = _select_schemas(inspector, schemas)
    tables: list[dict] = []

    with engine.connect() as conn:
        for schema in selected_schemas:
            relations = [(name, "table") for name in inspector.get_table_names(schema=schema)]
            if include_views:
                relations.extend((name, "view") for name in inspector.get_view_names(schema=schema))
            for relation_name, kind in sorted(relations):
                tables.append(
                    _profile_relation(
                        conn,
                        inspector,
                        schema=schema,
                        name=relation_name,
                        kind=kind,
                        sample_limit=sample_limit,
                        profile_columns=profile_columns,
                    )
                )

    return {
        "source": "postgresql",
        "schemas": selected_schemas,
        "summary": {
            "table_count": sum(1 for table in tables if table["kind"] == "table"),
            "view_count": sum(1 for table in tables if table["kind"] == "view"),
            "column_count": sum(len(table["columns"]) for table in tables),
            "foreign_key_count": sum(len(table["foreign_keys"]) for table in tables),
        },
        "tables": tables,
    }


def _select_schemas(inspector: sa.Inspector, requested: Optional[list[str]]) -> list[str]:
    available = set(inspector.get_schema_names())
    if requested:
        missing = sorted(set(requested) - available)
        if missing:
            raise ValueError(f"schema(s) not found: {', '.join(missing)}")
        return sorted(dict.fromkeys(requested))
    if "public" in available:
        return ["public"]
    return sorted(schema for schema in available if schema not in _SYSTEM_SCHEMAS and not schema.startswith("pg_"))


def _profile_relation(
    conn: sa.Connection,
    inspector: sa.Inspector,
    *,
    schema: str,
    name: str,
    kind: str,
    sample_limit: int,
    profile_columns: bool,
) -> dict:
    metadata = sa.MetaData()
    relation = sa.Table(name, metadata, autoload_with=conn, schema=schema)
    primary_key = (inspector.get_pk_constraint(name, schema=schema) or {}).get("constrained_columns") or []
    foreign_keys = _foreign_keys(inspector.get_foreign_keys(name, schema=schema), default_schema=schema)
    row_count = _row_count(conn, relation)
    columns = []
    for column in inspector.get_columns(name, schema=schema):
        column_name = column["name"]
        info = {
            "name": column_name,
            "type": str(column["type"]),
            "nullable": bool(column.get("nullable", True)),
            "default": column.get("default"),
            "ordinal_position": len(columns) + 1,
            "primary_key": column_name in primary_key,
            "foreign_key": _column_fk_targets(column_name, foreign_keys),
        }
        if profile_columns:
            info["profile"] = _column_profile(conn, relation, column_name, sample_limit=sample_limit)
        columns.append(info)

    return {
        "schema": schema,
        "name": name,
        "kind": kind,
        "row_count": row_count,
        "primary_key": primary_key,
        "foreign_keys": foreign_keys,
        "columns": columns,
    }


def _foreign_keys(raw_foreign_keys: Iterable[dict], *, default_schema: str) -> list[dict]:
    keys: list[dict] = []
    for fk in raw_foreign_keys:
        keys.append(
            {
                "name": fk.get("name"),
                "columns": list(fk.get("constrained_columns") or []),
                "target_schema": fk.get("referred_schema") or default_schema,
                "target_table": fk.get("referred_table"),
                "target_columns": list(fk.get("referred_columns") or []),
            }
        )
    return keys


def _column_fk_targets(column_name: str, foreign_keys: list[dict]) -> list[dict]:
    targets = []
    for fk in foreign_keys:
        for idx, source_column in enumerate(fk["columns"]):
            if source_column != column_name:
                continue
            target_columns = fk["target_columns"]
            targets.append(
                {
                    "constraint": fk["name"],
                    "target_schema": fk["target_schema"],
                    "target_table": fk["target_table"],
                    "target_column": target_columns[idx] if idx < len(target_columns) else None,
                }
            )
    return targets


def _row_count(conn: sa.Connection, relation: sa.Table) -> int:
    return int(conn.execute(sa.select(sa.func.count()).select_from(relation)).scalar_one())


def _column_profile(conn: sa.Connection, relation: sa.Table, column_name: str, *, sample_limit: int) -> dict:
    column = relation.c[column_name]
    profile: dict[str, Any] = {}
    try:
        profile["null_count"] = int(
            conn.execute(sa.select(sa.func.count()).select_from(relation).where(column.is_(None))).scalar_one()
        )
        profile["distinct_count"] = int(
            conn.execute(sa.select(sa.func.count(sa.distinct(column))).select_from(relation)).scalar_one()
        )
        if sample_limit:
            rows = conn.execute(
                sa.select(column.label("value"), sa.func.count().label("count"))
                .select_from(relation)
                .where(column.is_not(None))
                .group_by(column)
                .order_by(sa.desc(sa.literal_column("count")))
                .limit(sample_limit)
            )
            profile["sample_values"] = [
                {"value": _jsonable(row.value), "count": int(row.count)}
                for row in rows
            ]
        else:
            profile["sample_values"] = []
    except Exception as exc:  # noqa: BLE001 - unsupported column types should not fail profiling
        profile["error"] = f"{type(exc).__name__}: {exc}"
        profile.setdefault("sample_values", [])
    return profile


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value
