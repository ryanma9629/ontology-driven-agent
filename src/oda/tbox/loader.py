"""Load and validate an oda.yaml T-Box file (SPEC §4)."""

from __future__ import annotations

from pathlib import Path
from typing import Union

import yaml
from pydantic import ValidationError

from ..rules.registry import validate_rule_references
from .model import _PASCAL_RE, TBox, inverse_cardinality


class TBoxError(Exception):
    """A formatted T-Box load/validation failure."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors or []


def _format_pydantic_error(exc: ValidationError) -> list[str]:
    out: list[str] = []
    for err in exc.errors():
        loc = ".".join(str(part) for part in err["loc"]) or "<root>"
        out.append(f"{loc}: {err['msg']}")
    return out


def _semantic_errors(raw: dict) -> list[str]:
    """Cross-reference checks run on the raw data, independent of Pydantic.

    These live outside the model so they are reported together with
    field-level errors instead of being suppressed when field validation
    fails. The model enforces the same rules for programmatic use.
    """
    errors: list[str] = []
    object_types = raw.get("object_types")
    if not isinstance(object_types, dict):
        return errors

    for name in object_types:
        if not _PASCAL_RE.match(str(name)):
            errors.append(f"object_types.{name}: object type name {name!r} must be PascalCase")

    for name, ot in object_types.items():
        if not isinstance(ot, dict):
            continue
        links = ot.get("links")
        if not isinstance(links, dict):
            continue
        for lname, link in links.items():
            if not isinstance(link, dict):
                continue
            target = link.get("target")
            if isinstance(target, str) and target not in object_types:
                errors.append(
                    f"object_types.{name}.links.{lname}: unknown target object type {target!r}"
                )
            inverse = link.get("inverse")
            if (
                isinstance(inverse, str)
                and isinstance(target, str)
                and target in object_types
                and isinstance(object_types[target], dict)
            ):
                target_links = object_types[target].get("links") or {}
                if not isinstance(target_links, dict):
                    continue
                if inverse not in target_links:
                    errors.append(
                        f"object_types.{name}.links.{lname}: inverse {inverse!r} "
                        f"is not a link of target {target!r}"
                    )
                    continue
                inverse_link = target_links[inverse]
                if not isinstance(inverse_link, dict):
                    continue
                inverse_path = f"object_types.{target}.links.{inverse}"
                inverse_target = inverse_link.get("target")
                if isinstance(inverse_target, str) and inverse_target != name:
                    errors.append(
                        f"{inverse_path}: inverse link {target}.{inverse} "
                        f"targets {inverse_target!r}, expected {name!r}"
                    )
                if inverse_link.get("inverse") != lname:
                    errors.append(
                        f"{inverse_path}: inverse link {target}.{inverse} "
                        f"must declare inverse {lname!r}"
                    )
                cardinality = link.get("cardinality")
                inverse_cardinality_value = inverse_link.get("cardinality")
                if cardinality in ("1:1", "1:N", "N:1", "M:N") and (
                    inverse_cardinality_value in ("1:1", "1:N", "N:1", "M:N")
                    and inverse_cardinality_value != inverse_cardinality(cardinality)
                ):
                    expected = inverse_cardinality(cardinality)
                    errors.append(
                        f"{inverse_path}: inverse link {target}.{inverse} "
                        f"has cardinality {inverse_cardinality_value!r}, expected {expected!r}"
                    )
    return errors


def _action_is_write(action) -> bool:
    if action.effect == "sql":
        return bool(action.sql and action.sql.write)
    return bool(action.http and action.http.write)


def _strict_errors(tbox: TBox) -> list[str]:
    """Deterministic production-contract checks.

    These checks deliberately stop at service-readiness. Subjective ontology
    quality signals such as "too table-shaped" or "weak naming" belong in a
    future lint command, not in strict validation.
    """
    errors: list[str] = []
    if tbox.version not in (2, 3, 4):
        errors.append("strict mode requires version: 2, 3, or 4")

    for warning in tbox.warnings:
        errors.append(warning)

    for object_name, object_type in tbox.object_types.items():
        if object_type.domain and object_type.domain not in tbox.domains:
            # Usually already present as a warning; keep this guard explicit
            # for programmatically constructed models.
            error = (
                f"object_types.{object_name}: domain {object_type.domain!r} "
                "is not declared in 'domains'"
            )
            if error not in errors:
                errors.append(error)

        for action_name, action in object_type.actions.items():
            action_path = f"object_types.{object_name}.actions.{action_name}"
            if _action_is_write(action) and "idempotent" not in action.model_fields_set:
                errors.append(f"{action_path}: write actions must declare idempotent")
            for param_name, param in action.inputs.items():
                if not param.description:
                    errors.append(f"{action_path}.inputs.{param_name}: strict mode requires description")
            for param_name, param in action.outputs.items():
                if not param.description:
                    errors.append(f"{action_path}.outputs.{param_name}: strict mode requires description")

    return errors


def parse_tbox(raw: object, *, strict: bool = False) -> TBox:
    """Validate a parsed YAML mapping and return a TBox.

    Raises TBoxError with field-level messages on any failure. Field-level
    and cross-reference errors are reported together in one pass.
    """
    if not isinstance(raw, dict):
        raise TBoxError(f"top level must be a mapping, got {type(raw).__name__}")

    errors = _semantic_errors(raw)
    try:
        tbox = TBox.model_validate(raw)
    except ValidationError as exc:
        for line in _format_pydantic_error(exc):
            if any(sem in line for sem in errors):
                continue  # already reported by the semantic pass
            errors.append(line)
        raise TBoxError(
            f"{len(errors)} validation error(s): {'; '.join(errors)}", errors=errors
        ) from exc

    errors.extend(validate_rule_references(tbox))
    if errors:
        raise TBoxError(
            f"{len(errors)} validation error(s): {'; '.join(errors)}", errors=errors
        )

    if strict:
        errors.extend(_strict_errors(tbox))
        if errors:
            raise TBoxError(
                f"{len(errors)} strict validation error(s): {'; '.join(errors)}", errors=errors
            )

    return tbox


def load_tbox(path: Union[str, Path], *, strict: bool = False) -> TBox:
    """Read, parse, and validate the T-Box file at *path*.

    Raises TBoxError with formatted, field-level messages on any failure.
    YAML syntax errors include the line and column of the problem.
    """
    p = Path(path)
    try:
        text = p.read_text(encoding="utf-8")
    except OSError as exc:
        raise TBoxError(f"cannot read {p}: {exc}") from exc

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f"line {mark.line + 1}, column {mark.column + 1}" if mark else "unknown position"
        problem = getattr(exc, "problem", None) or str(exc)
        raise TBoxError(f"YAML parse error at {where}: {problem}") from exc

    if raw is None:
        raise TBoxError("file is empty")

    return parse_tbox(raw, strict=strict)
