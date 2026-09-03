"""Read-only SQL inspection used to prepare safe Action previews."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa

from ...errors import OdaError
from .contracts import ActionInspection, ActionIntent, ActionPreview, ResolvedAction
from .sql_guard import validate_action_sql


def inspect_sql(
    engine: sa.Engine,
    resolved: ResolvedAction,
    intent: ActionIntent,
    *,
    connection: sa.Connection | None = None,
) -> ActionInspection:
    """Run the declared inspection with trusted bindings and no business write."""
    sql = resolved.action.sql
    if sql is None:
        raise OdaError("action_configuration_error", "SQL Action has no SQL binding")
    if sql.write and not sql.inspection_statement:
        raise OdaError(
            "action_configuration_error",
            f"mutating Action {resolved.action_id} requires inspection_statement for preview",
        )
    if not sql.write:
        return ActionInspection(
            allowed=True,
            preview=ActionPreview(available=False, limitation="Read Actions do not provide a change preview."),
        )

    owns_connection = connection is None
    validate_action_sql(sql.inspection_statement, write=False)
    conn = connection or engine.connect()
    transaction = None
    try:
        if owns_connection:
            transaction = conn.begin()
            if conn.dialect.name == "postgresql":
                conn.execute(sa.text("SET TRANSACTION READ ONLY"))
        result = conn.execute(
            sa.text(sql.inspection_statement).execution_options(stream_results=True),
            {
                **intent.bound_parameters,
                "_oda_tenant_id": intent.actor.tenant_id,
                "_oda_principal_id": intent.actor.principal_id,
            },
        )
        if not result.returns_rows:
            raise OdaError("action_configuration_error", "Action inspection_statement must return one row")
        try:
            rows = result.mappings().fetchmany(2)
        finally:
            result.close()
    finally:
        if transaction is not None:
            transaction.rollback()
        if owns_connection:
            conn.close()

    if not rows:
        return ActionInspection(
            allowed=False,
            reason_code="target_not_found",
            message="The Action target was not found.",
            preview=ActionPreview(available=False),
        )
    if len(rows) != 1:
        raise OdaError("action_configuration_error", "Action inspection_statement must return at most one row")
    return _inspection_from_row(dict(rows[0]), resolved)


def _inspection_from_row(row: dict[str, Any], resolved: ResolvedAction) -> ActionInspection:
    if "allowed" not in row or not isinstance(row["allowed"], (bool, int)):
        raise OdaError("action_configuration_error", "Action inspection result requires boolean allowed")
    if isinstance(row["allowed"], int) and row["allowed"] not in (0, 1):
        raise OdaError("action_configuration_error", "Action inspection result requires boolean allowed")
    state = _json_object(row.get("state"), field_name="state")
    preview_value = row.get("preview")
    preview = _preview(preview_value, resolved)
    reason_code = row.get("reason_code")
    message = row.get("message")
    if reason_code is not None and not isinstance(reason_code, str):
        raise OdaError("action_configuration_error", "Action inspection reason_code must be a string")
    if message is not None and not isinstance(message, str):
        raise OdaError("action_configuration_error", "Action inspection message must be a string")
    return ActionInspection(
        allowed=bool(row["allowed"]),
        state=state,
        preview=preview,
        reason_code=reason_code,
        message=message,
    )


def _json_object(value: Any, *, field_name: str) -> dict[str, Any]:
    parsed = _parse_json(value, field_name)
    if not isinstance(parsed, dict):
        raise OdaError("action_configuration_error", f"Action inspection {field_name} must be a JSON object")
    return parsed


def _preview(value: Any, resolved: ResolvedAction) -> ActionPreview:
    if value is None:
        return ActionPreview(available=False)
    parsed = _parse_json(value, "preview")
    if not isinstance(parsed, list):
        raise OdaError("action_configuration_error", "Action inspection preview must be a JSON array")
    changes: list[dict[str, Any]] = []
    for change in parsed:
        if not isinstance(change, dict):
            raise OdaError("action_configuration_error", "Action inspection preview changes must be objects")
        if set(change) - {"property", "link", "before", "after"}:
            raise OdaError("action_configuration_error", "Action preview contains undeclared fields")
        property_name = change.get("property")
        link_name = change.get("link")
        if (property_name is None) == (link_name is None):
            raise OdaError("action_configuration_error", "Action preview change requires exactly one property or link")
        if property_name is not None:
            property_def = resolved.object_type.properties.get(property_name)
            if property_def is None or property_def.visibility != "public":
                raise OdaError("action_configuration_error", "Action preview refers to an unknown public Property")
        if link_name is not None and link_name not in resolved.object_type.links:
            raise OdaError("action_configuration_error", "Action preview refers to an unknown Link")
        changes.append(change)
    return ActionPreview(available=True, changes=changes)


def _parse_json(value: Any, field_name: str) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError as exc:
            raise OdaError("action_configuration_error", f"Action inspection {field_name} must contain JSON") from exc
    return value
