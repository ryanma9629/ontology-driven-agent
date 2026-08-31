"""Schema-drift detection (ADR-0005): T-Box mappings vs information_schema.

At load time, ``check_mapping`` validates every mapping element the
rewrite engine will touch: object-type sources (tables/views), key and
property columns (plain columns and JSON-path base columns), link FK
columns (the side that owns them depends on cardinality), and M:N join
tables. Expression sources are skipped — they are the author's SQL.

At query time, a broken mapping surfaces as ``schema_drift`` instead of a
generic ``db_error`` (see ``oda.transport.rest.envelope``).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

import sqlalchemy as sa

from ..abox.modeled_sql.catalog import Navigation, SemanticCatalog
from ..abox.modeled_sql.execute import ModeledSqlExecutor
from ..abox.modeled_sql.rewrite import rewrite_modeled_sql
from ..abox.modeled_sql.validate import parse_and_validate_modeled_sql
from ..errors import OdaError
from ..runtime.config import QueryConfig
from .model import TBox

_SIMPLE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_JSONPATH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*)$")
_RELATION_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*\.)?[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class MappingIssue:
    """One broken mapping element, addressed by its T-Box path."""

    path: str
    kind: str  # missing_table | missing_column | unexecutable_link
    message: str


def _relation_exists(conn: sa.Connection, source: str) -> bool:
    if not _RELATION_RE.match(source):
        return False
    row = conn.execute(sa.text("SELECT to_regclass(:name) IS NOT NULL"), {"name": source}).scalar()
    return bool(row)


def _column_exists(conn: sa.Connection, source: str, column: str) -> bool:
    parts = source.split(".")
    table = parts[-1]
    schema = parts[0] if len(parts) == 2 else None
    row = conn.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1 FROM information_schema.columns
                WHERE table_name = :table
                  AND column_name = :column
                  AND table_schema = COALESCE(:schema, (SELECT current_schema()))
            )
            """
        ),
        {"table": table, "column": column, "schema": schema},
    ).scalar()
    return bool(row)


def _property_column(prop_source: Optional[str], prop_name: str) -> Optional[str]:
    """The physical column a property resolves to, or None if not checkable."""
    source = prop_source or prop_name
    if _SIMPLE_IDENT_RE.match(source):
        return source
    match = _JSONPATH_RE.match(source)
    if match:
        return match.group(1)
    return None  # raw SQL expression — author's responsibility


def check_mapping(engine: sa.Engine, tbox: TBox) -> list[MappingIssue]:
    """Return every mapping element that does not match the physical schema."""
    issues: list[MappingIssue] = []
    with engine.connect() as conn:
        for name, ot in tbox.object_types.items():
            base = f"object_types.{name}"
            if not _relation_exists(conn, ot.source):
                issues.append(
                    MappingIssue(
                        base,
                        "missing_table",
                        f"source {ot.source!r} is not a table or view",
                    )
                )
                continue  # nothing else is checkable without the relation

            for key_part in ot.key_parts:
                key_prop = ot.properties.get(key_part)
                key_column = _property_column(
                    key_prop.source if key_prop is not None else None, key_part
                )
                if key_column is not None and not _column_exists(conn, ot.source, key_column):
                    issues.append(
                        MappingIssue(
                            base,
                            "missing_column",
                            f"key part {key_part!r} maps to missing column "
                            f"{key_column!r} on {ot.source!r}",
                        )
                    )

            for pname, prop in ot.properties.items():
                column = _property_column(prop.source, pname)
                if column is not None and not _column_exists(conn, ot.source, column):
                    issues.append(
                        MappingIssue(
                            f"{base}.properties.{pname}",
                            "missing_column",
                            f"column {column!r} not found on {ot.source!r}",
                        )
                    )

            for lname, link in ot.links.items():
                if tbox.version == 4:
                    assert link.binding is not None
                    through = link.binding.through
                    if through is None:
                        # Direct bindings use declared Properties.  Their physical
                        # columns are checked above, including internal keys.
                        continue
                    if not _relation_exists(conn, through.join_table):
                        issues.append(
                            MappingIssue(
                                f"{base}.links.{lname}",
                                "missing_table",
                                f"join table {through.join_table!r} not found",
                            )
                        )
                        continue
                    for side, columns in (
                        ("source", through.source_columns),
                        ("target", through.target_columns),
                    ):
                        for column in columns:
                            if _column_exists(conn, through.join_table, column):
                                continue
                            issues.append(
                                MappingIssue(
                                    f"{base}.links.{lname}",
                                    "missing_column",
                                    f"{side} column {column!r} not found on "
                                    f"{through.join_table!r}",
                                )
                            )
                    continue

                source = link.source
                assert source is not None
                if source.via is not None:
                    if link.cardinality in ("1:1", "N:1"):
                        table = ot.source
                    else:  # 1:N: the FK lives on the target's table
                        target = tbox.object_types.get(link.target)
                        table = target.source if target is not None else None
                    if table is not None and not _column_exists(conn, table, source.via):
                        issues.append(
                            MappingIssue(
                                f"{base}.links.{lname}",
                                "missing_column",
                                f"FK column {source.via!r} not found on {table!r}",
                            )
                        )
                elif source.join_table is not None:
                    if not _relation_exists(conn, source.join_table):
                        issues.append(
                            MappingIssue(
                                f"{base}.links.{lname}",
                                "missing_table",
                                f"join table {source.join_table!r} not found",
                            )
                        )
                    else:
                        for side, columns in (("left", source.left), ("right", source.right)):
                            for col in columns if isinstance(columns, list) else [columns]:
                                assert col is not None  # LinkSource validates both sides
                                if _column_exists(conn, source.join_table, col):
                                    continue
                                issues.append(
                                    MappingIssue(
                                        f"{base}.links.{lname}",
                                        "missing_column",
                                        f"{side} column {col!r} not found on "
                                        f"{source.join_table!r}",
                                    )
                                )
                # condition sources are raw SQL — author's responsibility
    return issues


def _navigation_path(navigation: Navigation) -> str:
    """Return the authored T-Box Link path for either catalog navigation direction."""
    if navigation.is_inverse:
        assert navigation.inverse_name is not None
        return f"object_types.{navigation.target_model}.links.{navigation.inverse_name}"
    return f"object_types.{navigation.source_model}.links.{navigation.name}"


def check_executable_links(
    engine: sa.Engine,
    catalog: SemanticCatalog,
    query_config: QueryConfig,
) -> list[MappingIssue]:
    """Execute one bounded public Modeled SQL probe for every Link direction.

    Structural introspection proves that mapped relations and columns exist; it
    cannot prove that a generated bridge predicate is ordered correctly.  This
    check intentionally validates and rewrites the same public Link grammar an
    agent uses, then executes a one-row probe without exposing physical SQL.
    """
    executor = ModeledSqlExecutor(engine)
    issues: list[MappingIssue] = []
    for navigation in catalog.navigations:
        statement = (
            "SELECT 1 AS link_probe "
            f"FROM {navigation.source_model} AS source "
            f"JOIN {navigation.target_model} AS target ON source.{navigation.name} = target "
            "LIMIT 1"
        )
        try:
            validated = parse_and_validate_modeled_sql(statement, {}, catalog, query_config)
            physical = rewrite_modeled_sql(validated, catalog)
            executor.execute(physical, validated.bound_parameters, query_config)
        except OdaError as exc:
            issues.append(
                MappingIssue(
                    _navigation_path(navigation),
                    "unexecutable_link",
                    f"Modeled SQL Link probe failed with {exc.code}.",
                )
            )
    return issues
