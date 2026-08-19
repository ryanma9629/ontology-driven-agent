"""Load and validate an ontoda.yaml T-Box file (SPEC §4)."""

from __future__ import annotations

from pathlib import Path
from typing import Union

import yaml
from pydantic import ValidationError

from .model import _PASCAL_RE, TBox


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
                if inverse not in target_links:
                    errors.append(
                        f"object_types.{name}.links.{lname}: inverse {inverse!r} "
                        f"is not a link of target {target!r}"
                    )
    return errors


def parse_tbox(raw: object) -> TBox:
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
        raise TBoxError(f"{len(errors)} validation error(s)", errors=errors) from exc

    return tbox


def load_tbox(path: Union[str, Path]) -> TBox:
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

    return parse_tbox(raw)
