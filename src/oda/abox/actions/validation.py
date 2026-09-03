"""Validation and stable fingerprints derived from a T-Box Action."""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from ...errors import OdaError
from ...tbox.model import KeyDef, ParamDef, PropertyDef, TBox
from .contracts import ActionActor, ActionInspection, ActionIntent, InvocationRecord, InvokeActionRequest, ResolvedAction

_RESERVED_BINDINGS = {"id", "_oda_tenant_id", "_oda_principal_id"}


def resolve_action(
    tbox: TBox,
    schema_ver: str,
    concept: str,
    action: str,
    *,
    adapter_version: str = "builtin-v1",
) -> ResolvedAction:
    object_type = tbox.object_types.get(concept)
    if object_type is None:
        raise OdaError("unknown_concept", f"unknown object type {concept!r}")
    definition = object_type.actions.get(action)
    if definition is None:
        raise OdaError("unknown_concept", f"action {action!r} not found on object type {concept!r}")
    return ResolvedAction(
        concept=concept,
        action_name=action,
        object_type=object_type,
        action=definition,
        schema_ver=schema_ver,
        execution_ver=_fingerprint({
            "adapter_version": adapter_version,
            "definition": definition.model_dump(mode="json", exclude_none=True),
        }),
        input_schema=parameter_schema(definition.inputs),
        output_schema=parameter_schema(definition.outputs),
    )


def validate_intent(
    actor: ActionActor,
    request: InvokeActionRequest,
    resolved: ResolvedAction,
) -> ActionIntent:
    if request.mode not in {"preview", "execute"} or request.invocation_id is not None:
        raise OdaError("validation_error", "a new Action intent requires preview or execute mode")
    if request.concept != resolved.concept or request.action != resolved.action_name:
        raise OdaError("validation_error", "request does not match the resolved Action")
    if request.expected_schema_ver is not None and request.expected_schema_ver != resolved.schema_ver:
        raise OdaError("schema_drift", "the requested Action schema version is no longer current")
    target_key = _normalize_key(resolved, request.key)
    args = _normalize_parameters(resolved.action.inputs, request.args or {}, kind="input")
    if request.idempotency_key is not None:
        if not request.idempotency_key.strip() or len(request.idempotency_key) > 128:
            raise OdaError("validation_error", "idempotency_key must be a non-empty string of at most 128 characters")
    if _is_write(resolved) and request.idempotency_key is None:
        raise OdaError("validation_error", "mutating actions require idempotency_key")
    bound = _bound_parameters(resolved, target_key, args)
    return ActionIntent(
        actor=actor,
        resolved=resolved,
        target_key=target_key,
        args=args,
        bound_parameters=bound,
        idempotency_key=request.idempotency_key,
        expected_schema_ver=request.expected_schema_ver,
    )


def validate_outputs(resolved: ResolvedAction, value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise OdaError("validation_error", "Action outputs must be an object")
    return _normalize_parameters(resolved.action.outputs, value, kind="output")


def frozen_validation_contract(intent: ActionIntent) -> dict:
    resolved = intent.resolved
    return {
        "inputs": resolved.input_schema, "outputs": resolved.output_schema,
        "parameters": {name: param.model_dump(mode="json") for name, param in resolved.action.inputs.items()},
        "keys": {name: _property_parameter(resolved.object_type.properties[name]).model_dump(mode="json")
                 for name in resolved.object_type.key_parts},
    }


def validate_replay(request: InvokeActionRequest, record: InvocationRecord) -> None:
    """Validate against the original contract, never today's Action catalog."""
    if request.concept != record.concept or request.action != record.action_name:
        raise OdaError("conflict", "idempotency_key is bound to a different Action intent")
    if request.expected_schema_ver is not None and request.expected_schema_ver != record.schema_ver:
        raise OdaError("conflict", "expected_schema_ver conflicts with the recorded invocation")
    contract = record.validation_contract or {}
    if "parameters" not in contract or "keys" not in contract:
        raise OdaError("conflict", "Frozen validation is unavailable; inspect status by invocation_id")
    args = _normalize_parameters({n: ParamDef.model_validate(p) for n, p in contract["parameters"].items()},
                                 request.args or {}, kind="input")
    keys = contract["keys"]
    raw_key = request.key
    if raw_key is not None and not isinstance(raw_key, dict) and len(keys) == 1:
        raw_key = {next(iter(keys)): raw_key}
    if raw_key is None:
        key = None
    else:
        if not isinstance(raw_key, dict) or set(raw_key) != set(keys):
            raise OdaError("conflict", "idempotency_key is bound to a different Action target")
        key = {n: _normalize_scalar(n, raw_key[n], ParamDef.model_validate(p)) for n, p in keys.items()}
    if _fingerprint({"key": key, "args": args}) != _fingerprint({"key": record.target_key, "args": record.args}):
        raise OdaError("conflict", "idempotency_key is bound to a different Action intent")


def request_fingerprint(intent: ActionIntent) -> str:
    return _fingerprint(
        {
            "tenant_id": intent.actor.tenant_id,
            "principal_id": intent.actor.principal_id,
            "action": intent.resolved.action_id,
            "schema_ver": intent.resolved.schema_ver,
            "execution_ver": intent.resolved.execution_ver,
            "target_key": intent.target_key,
            "args": intent.args,
        }
    )


def inspection_fingerprint(inspection: ActionInspection) -> str:
    return _fingerprint(
        {
            "allowed": inspection.allowed,
            "state": inspection.state,
            "preview": {
                "available": inspection.preview.available,
                "changes": inspection.preview.changes,
                "limitation": inspection.preview.limitation,
            },
            "reason_code": inspection.reason_code,
        }
    )


def _normalize_key(resolved: ResolvedAction, supplied: Any) -> dict[str, Any] | None:
    parts = resolved.object_type.key_parts
    if supplied is None:
        if _is_write(resolved):
            raise OdaError("validation_error", "mutating actions require a target key")
        return None
    if len(parts) == 1 and not isinstance(supplied, dict):
        raw_key = {parts[0]: supplied}
    elif isinstance(supplied, dict):
        if set(supplied) != set(parts):
            raise OdaError("validation_error", f"target key must contain exactly {parts!r}")
        raw_key = {part: supplied[part] for part in parts}
    else:
        raise OdaError("validation_error", f"composite target key must be an object with parts {parts!r}")
    normalized: dict[str, Any] = {}
    for part, value in raw_key.items():
        property_def = resolved.object_type.properties.get(part)
        if property_def is None:
            raise OdaError("validation_error", f"target key part {part!r} is not a declared Property")
        normalized[part] = _normalize_scalar(part, value, _property_parameter(property_def))
    return normalized


def _bound_parameters(
    resolved: ResolvedAction, target_key: dict[str, Any] | None, args: dict[str, Any]
) -> dict[str, Any]:
    for name in args:
        if name in _RESERVED_BINDINGS or name.startswith("key_"):
            raise OdaError("validation_error", f"input {name!r} is reserved for target binding")
    if target_key is None:
        return dict(args)
    parts = resolved.object_type.key_parts
    if len(parts) == 1:
        parameters: dict[str, Any] = {"id": target_key[parts[0]]}
    else:
        parameters = {"id": target_key}
    if isinstance(resolved.object_type.key, KeyDef):
        parameters.update({f"key_{part}": target_key[part] for part in parts})
    parameters.update(args)
    return parameters


def _normalize_parameters(
    definitions: dict[str, ParamDef], raw: dict[str, Any], *, kind: str
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise OdaError("validation_error", f"Action {kind}s must be an object")
    unknown = sorted(set(raw) - set(definitions))
    if unknown:
        raise OdaError("validation_error", f"unknown {kind} {unknown[0]!r}")
    normalized: dict[str, Any] = {}
    for name, definition in definitions.items():
        if name not in raw:
            if definition.required:
                raise OdaError("validation_error", f"missing required {kind} {name!r}")
            continue
        normalized[name] = _normalize_scalar(name, raw[name], definition)
    return normalized


def _normalize_scalar(name: str, value: Any, definition: ParamDef) -> Any:
    type_name = definition.type
    if type_name == "string":
        if not isinstance(value, str):
            raise OdaError("validation_error", f"{name} must be a string")
        if definition.min_length is not None and len(value) < definition.min_length:
            raise OdaError("validation_error", f"{name} must contain at least {definition.min_length} characters")
        if definition.max_length is not None and len(value) > definition.max_length:
            raise OdaError("validation_error", f"{name} must contain at most {definition.max_length} characters")
        if definition.pattern is not None and re.search(definition.pattern, value) is None:
            raise OdaError("validation_error", f"{name} must match its declared pattern")
        return value
    if type_name == "int":
        if type(value) is not int:
            raise OdaError("validation_error", f"{name} must be an int")
        normalized: Any = value
    elif type_name == "float":
        if type(value) is not float or not math.isfinite(value):
            raise OdaError("validation_error", f"{name} must be a finite float")
        normalized = value
    elif type_name == "decimal":
        normalized = _decimal_wire(name, value)
    elif type_name == "boolean":
        if type(value) is not bool:
            raise OdaError("validation_error", f"{name} must be a boolean")
        return value
    elif type_name == "date":
        if not isinstance(value, str):
            raise OdaError("validation_error", f"{name} must be an ISO date string")
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise OdaError("validation_error", f"{name} must be an ISO date string") from exc
    elif type_name == "datetime":
        if not isinstance(value, str):
            raise OdaError("validation_error", f"{name} must be an ISO datetime string")
        try:
            return datetime.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise OdaError("validation_error", f"{name} must be an ISO datetime string") from exc
    elif type_name == "time":
        if not isinstance(value, str):
            raise OdaError("validation_error", f"{name} must be an ISO time string")
        try:
            return time.fromisoformat(value).isoformat()
        except ValueError as exc:
            raise OdaError("validation_error", f"{name} must be an ISO time string") from exc
    elif type_name == "uuid":
        if not isinstance(value, str):
            raise OdaError("validation_error", f"{name} must be a UUID string")
        try:
            return str(UUID(value))
        except ValueError as exc:
            raise OdaError("validation_error", f"{name} must be a UUID string") from exc
    elif type_name == "enum":
        if not isinstance(value, str) or value not in (definition.values or []):
            raise OdaError("validation_error", f"{name} must be one of its declared enum values")
        return value
    elif type_name == "json":
        try:
            json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise OdaError("validation_error", f"{name} must be JSON-serializable") from exc
        return value
    else:  # pragma: no cover - ScalarType is closed by the T-Box model.
        raise OdaError("validation_error", f"unsupported parameter type {type_name!r}")
    _enforce_numeric_bounds(name, normalized, definition)
    return normalized


def _decimal_wire(name: str, value: Any) -> str:
    if not isinstance(value, (str, Decimal)) or isinstance(value, bool):
        raise OdaError("validation_error", f"{name} must be a decimal string")
    try:
        decimal = Decimal(value)
    except (InvalidOperation, ValueError) as exc:
        raise OdaError("validation_error", f"{name} must be a decimal string") from exc
    if not decimal.is_finite():
        raise OdaError("validation_error", f"{name} must be a finite decimal")
    return format(decimal, "f")


def _enforce_numeric_bounds(name: str, value: Any, definition: ParamDef) -> None:
    number = Decimal(value) if definition.type != "float" else Decimal(str(value))
    if definition.minimum is not None and number < definition.minimum:
        raise OdaError("validation_error", f"{name} must be at least {definition.minimum}")
    if definition.maximum is not None and number > definition.maximum:
        raise OdaError("validation_error", f"{name} must be at most {definition.maximum}")


def _property_parameter(property_def: PropertyDef) -> ParamDef:
    values = [value.value for value in property_def.values or []] or None
    return ParamDef(type=property_def.type, values=values)


def parameter_schema(definitions: dict[str, ParamDef]) -> dict[str, Any]:
    """Derive public JSON Schema from the sole authored parameter definitions."""
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {name: _scalar_schema(definition) for name, definition in definitions.items()},
        "required": [name for name, definition in definitions.items() if definition.required],
    }


def _scalar_schema(definition: ParamDef) -> dict[str, Any]:
    type_name = definition.type
    schema: dict[str, Any] = {
        "type": {
            "int": "integer",
            "float": "number",
            "decimal": "string",
            "boolean": "boolean",
        }.get(type_name, "string"),
        "description": definition.description or "",
    }
    if type_name == "decimal":
        schema["format"] = "decimal"
    elif type_name in {"date", "datetime", "time", "uuid"}:
        schema["format"] = "date-time" if type_name == "datetime" else type_name
    elif type_name == "json":
        schema.pop("type")  # JSON parameters may contain arrays or scalars too.
    if definition.values is not None:
        schema["enum"] = definition.values
    if definition.minimum is not None:
        if type_name == "decimal":
            schema["x-decimal-minimum"] = str(definition.minimum)
        else:
            schema["minimum"] = float(definition.minimum)
    if definition.maximum is not None:
        if type_name == "decimal":
            schema["x-decimal-maximum"] = str(definition.maximum)
        else:
            schema["maximum"] = float(definition.maximum)
    if definition.min_length is not None:
        schema["minLength"] = definition.min_length
    if definition.max_length is not None:
        schema["maxLength"] = definition.max_length
    if definition.pattern is not None:
        schema["pattern"] = definition.pattern
    return schema


def _is_write(resolved: ResolvedAction) -> bool:
    return bool(resolved.action.http and resolved.action.http.write) or bool(
        resolved.action.sql and resolved.action.sql.write
    )


def _fingerprint(value: dict[str, Any]) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
