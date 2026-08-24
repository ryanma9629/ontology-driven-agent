"""Read-only source database inspection for T-Box authoring.

This module intentionally reports the physical source profile only. It does
not generate Object Types, Properties, Links, or any T-Box YAML: the ontology
shape must still come from domain concepts and use cases.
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


def inspect_database(
    engine: Engine,
    *,
    schemas: Optional[list[str]] = None,
    include_views: bool = False,
    sample_limit: int = 5,
    profile_columns: bool = True,
) -> dict:
    """Return a read-only PostgreSQL source profile.

    The report is deliberately framed as an A-Box source inspection, not as an
    ontology scaffold. It helps authors understand candidate bindings before
    they design a business T-Box.
    """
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
                    _inspect_relation(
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
        "purpose": "source_profile_only_not_tbox",
        "schemas": selected_schemas,
        "summary": {
            "table_count": sum(1 for table in tables if table["kind"] == "table"),
            "view_count": sum(1 for table in tables if table["kind"] == "view"),
            "column_count": sum(len(table["columns"]) for table in tables),
            "foreign_key_count": sum(len(table["foreign_keys"]) for table in tables),
        },
        "tables": tables,
    }


def render_inspection_text(report: dict) -> str:
    """Render a compact human-readable source inspection report."""
    lines = [
        "Database inspection",
        "purpose: source profile only; this is not a generated T-Box",
        f"schemas: {', '.join(report['schemas'])}",
        (
            f"relations: {report['summary']['table_count']} tables, "
            f"{report['summary']['view_count']} views, "
            f"{report['summary']['column_count']} columns, "
            f"{report['summary']['foreign_key_count']} foreign keys"
        ),
        "",
    ]
    for table in report["tables"]:
        pk = ", ".join(table["primary_key"]) or "-"
        lines.append(
            f"- {table['schema']}.{table['name']} [{table['kind']}] "
            f"rows={table['row_count']} role={table['source_role']} pk={pk}"
        )
        if table["foreign_keys"]:
            for fk in table["foreign_keys"]:
                lines.append(
                    "  fk "
                    f"{', '.join(fk['columns'])} -> "
                    f"{fk['target_schema']}.{fk['target_table']}("
                    f"{', '.join(fk['target_columns'])})"
                )
        else:
            lines.append("  fk -")
        preview = ", ".join(column["name"] for column in table["columns"][:8])
        if len(table["columns"]) > 8:
            preview += ", ..."
        lines.append(f"  columns ({len(table['columns'])}): {preview}")
    return "\n".join(lines) + "\n"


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


def _inspect_relation(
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
        "source_role": _source_role(
            table_name=name,
            columns=columns,
            primary_key=primary_key,
            foreign_keys=foreign_keys,
            row_count=row_count,
        ),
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
    except Exception as exc:  # noqa: BLE001 - unsupported column types should not fail inspection
        profile["error"] = f"{type(exc).__name__}: {exc}"
        profile.setdefault("sample_values", [])
    return profile


def _source_role(
    *,
    table_name: str,
    columns: list[dict],
    primary_key: list[str],
    foreign_keys: list[dict],
    row_count: int,
) -> str:
    column_names = {column["name"] for column in columns}
    fk_columns = {column for fk in foreign_keys for column in fk["columns"]}
    non_key_columns = column_names - set(primary_key) - fk_columns
    if len(foreign_keys) >= 2 and set(primary_key).issubset(fk_columns) and len(non_key_columns) <= 1:
        return "join_table_candidate"

    lower_names = {name.lower() for name in column_names}
    has_time_or_amount = any(
        token in name
        for name in lower_names
        for token in ("date", "time", "amount", "total", "price", "quantity")
    )
    if foreign_keys and has_time_or_amount:
        return "fact_or_event_table_candidate"
    if not foreign_keys and row_count <= 1000 and any(
        name in lower_names or name.endswith("_name") for name in lower_names
    ):
        return "reference_table_candidate"
    if table_name.endswith("_type") or table_name.endswith("_status"):
        return "reference_table_candidate"
    return "entity_table_candidate"


def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value
