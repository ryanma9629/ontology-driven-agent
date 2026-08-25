"""Safe typed binding for deterministic Rule templates."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import TypeAdapter, ValidationError

from ..errors import OdaError
from ..tbox.model import ScalarType
from ..tbox.rules import RuleDef

_SCALAR_ADAPTERS: dict[ScalarType, TypeAdapter[Any]] = {
    "string": TypeAdapter(str),
    "int": TypeAdapter(int),
    "float": TypeAdapter(float),
    "decimal": TypeAdapter(Decimal),
    "boolean": TypeAdapter(bool),
    "date": TypeAdapter(date),
    "datetime": TypeAdapter(datetime),
    "time": TypeAdapter(time),
    "uuid": TypeAdapter(UUID),
    "enum": TypeAdapter(str),
    "json": TypeAdapter(Any),
}

_REFERENCE_KEYS = frozenset({"$input", "$constant"})


def _bind_scalar(name: str, scalar_type: ScalarType, value: Any) -> Any:
    try:
        return _SCALAR_ADAPTERS[scalar_type].validate_python(value)
    except ValidationError as exc:
        raise OdaError(
            "rule_input_invalid",
            f"rule value {name!r} is invalid for type {scalar_type!r}: {exc}",
        ) from exc


def bind_rule_values(rule: RuleDef, raw_inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and coerce caller inputs without allowing constant overrides."""
    unknown = sorted(set(raw_inputs) - set(rule.inputs))
    if unknown:
        raise OdaError(
            "rule_input_invalid",
            f"unknown rule input(s): {', '.join(repr(name) for name in unknown)}",
        )

    missing = sorted(
        name
        for name, definition in rule.inputs.items()
        if definition.required and name not in raw_inputs
    )
    if missing:
        raise OdaError(
            "rule_input_missing",
            f"missing required rule input(s): {', '.join(repr(name) for name in missing)}",
        )

    bound: dict[str, Any] = {}
    for name, value in raw_inputs.items():
        definition = rule.inputs[name]
        parsed = _bind_scalar(name, definition.type, value)
        if definition.type == "enum" and parsed not in (definition.values or []):
            raise OdaError(
                "rule_input_invalid",
                f"rule input {name!r} must be one of {definition.values!r}, got {parsed!r}",
            )
        bound[name] = parsed
    return bound


def bind_rule_constants(rule: RuleDef) -> dict[str, Any]:
    """Restore JSON-safe T-Box constants to their declared Python scalar types."""
    bound: dict[str, Any] = {}
    for name, definition in rule.constants.items():
        parsed = _bind_scalar(name, definition.type, definition.value)
        if definition.type == "enum" and parsed not in (definition.values or []):
            raise OdaError(
                "rule_input_invalid",
                f"rule constant {name!r} must be one of {definition.values!r}, got {parsed!r}",
            )
        bound[name] = parsed
    return bound


def bind_template(
    template: Any,
    inputs: Mapping[str, Any],
    constants: Mapping[str, Any],
) -> Any:
    """Recursively bind exact one-key references; never evaluate expressions."""
    if isinstance(template, str):
        if "$input" in template or "$constant" in template:
            raise OdaError(
                "rule_input_invalid",
                "rule template string interpolation is not supported; use an exact reference node",
            )
        return template

    if isinstance(template, Mapping):
        reference_keys = _REFERENCE_KEYS & set(template)
        if reference_keys:
            if len(template) != 1 or len(reference_keys) != 1:
                raise OdaError(
                    "rule_input_invalid",
                    "rule template reference nodes must contain exactly one key",
                )
            key = next(iter(reference_keys))
            name = template[key]
            if not isinstance(name, str):
                raise OdaError(
                    "rule_input_invalid",
                    f"rule template {key} reference name must be a string",
                )
            values = inputs if key == "$input" else constants
            if name not in values:
                kind = "input" if key == "$input" else "constant"
                raise OdaError(
                    "rule_input_invalid",
                    f"unknown rule template {kind} reference {name!r}",
                )
            return values[name]
        return {
            key: bind_template(value, inputs, constants)
            for key, value in template.items()
        }

    if isinstance(template, list):
        return [bind_template(value, inputs, constants) for value in template]

    return template


__all__ = [
    "bind_rule_constants",
    "bind_rule_values",
    "bind_template",
]
