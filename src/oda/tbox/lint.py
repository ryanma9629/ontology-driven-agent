"""Deterministic quality linting for Oda T-Boxes.

Validation answers whether a T-Box is structurally legal and service-ready.
Linting answers whether the ontology may be harder for agents and authors to
use. Findings are warnings by default; they are intentionally not parser or
service-contract errors.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from .model import TBox

Severity = Literal["warning"]

_MIN_DESCRIPTION_CHARS = 24
_LARGE_PROPERTY_SURFACE = 20
_TECHNICAL_PROPERTY_NAMES = {
    "created_at",
    "updated_at",
    "deleted_at",
    "deleted_by",
    "deleted_flag",
    "is_deleted",
    "row_version",
    "version",
    "etag",
    "sync_token",
}
_TECHNICAL_LINK_PREFIXES = ("fk_",)


@dataclass(frozen=True)
class TBoxLintFinding:
    """One deterministic T-Box quality finding."""

    severity: Severity
    code: str
    path: str
    message: str
    hint: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def _warning(code: str, path: str, message: str, hint: str) -> TBoxLintFinding:
    return TBoxLintFinding(
        severity="warning",
        code=code,
        path=path,
        message=message,
        hint=hint,
    )


def _too_short(text: str) -> bool:
    return len(text.strip()) < _MIN_DESCRIPTION_CHARS


def _is_technical_link_name(name: str) -> bool:
    return name.endswith("_id") or name.startswith(_TECHNICAL_LINK_PREFIXES)


def _incoming_link_counts(tbox: TBox) -> dict[str, int]:
    counts = {name: 0 for name in tbox.object_types}
    for object_type in tbox.object_types.values():
        for link in object_type.links.values():
            if link.target in counts:
                counts[link.target] += 1
    return counts


def lint_tbox(tbox: TBox) -> list[TBoxLintFinding]:
    """Return non-blocking ontology quality findings for a valid T-Box."""
    findings: list[TBoxLintFinding] = []
    incoming = _incoming_link_counts(tbox)

    for object_name, object_type in tbox.object_types.items():
        object_path = f"object_types.{object_name}"

        if not object_type.aliases:
            findings.append(
                _warning(
                    "object.missing_aliases",
                    object_path,
                    f"Object type {object_name!r} has no aliases.",
                    "Add domain terms users and agents may use for this concept.",
                )
            )

        if _too_short(object_type.description):
            findings.append(
                _warning(
                    "description.too_short",
                    f"{object_path}.description",
                    f"Object type {object_name!r} has a very short description.",
                    "Use a business-language description that distinguishes this concept.",
                )
            )

        if not object_type.links and incoming.get(object_name, 0) == 0:
            findings.append(
                _warning(
                    "object.isolated",
                    object_path,
                    f"Object type {object_name!r} is not connected by any links.",
                    "Connect core concepts through semantic links when the domain supports it.",
                )
            )

        if len(object_type.properties) > _LARGE_PROPERTY_SURFACE:
            findings.append(
                _warning(
                    "object.large_property_surface",
                    f"{object_path}.properties",
                    f"Object type {object_name!r} exposes {len(object_type.properties)} properties.",
                    "Review whether every property is useful for agent reasoning or querying.",
                )
            )

        for property_name in object_type.properties:
            property_path = f"{object_path}.properties.{property_name}"
            if property_name in _TECHNICAL_PROPERTY_NAMES:
                findings.append(
                    _warning(
                        "property.technical_name",
                        property_path,
                        f"Property {object_name}.{property_name} looks like a technical source field.",
                        "Expose technical fields only when they support business reasoning or attribution.",
                    )
                )

        for link_name, link in object_type.links.items():
            link_path = f"{object_path}.links.{link_name}"
            if _is_technical_link_name(link_name):
                findings.append(
                    _warning(
                        "link.technical_name",
                        link_path,
                        f"Link {object_name}.{link_name} looks named after a physical key.",
                        "Prefer a business relationship name, such as customer, invoices, or support_rep.",
                    )
                )
            if link.inverse is None:
                findings.append(
                    _warning(
                        "link.missing_inverse",
                        link_path,
                        f"Link {object_name}.{link_name} has no inverse.",
                        "Define an inverse when users naturally ask questions in both directions.",
                    )
                )
            if link.source.condition is not None:
                findings.append(
                    _warning(
                        "link.condition_source",
                        f"{link_path}.source.condition",
                        f"Link {object_name}.{link_name} uses a raw condition source.",
                        "Prefer via, join_table, or property pairs when the relationship can be modeled explicitly.",
                    )
                )

        for action_name, action in object_type.actions.items():
            is_write = bool(action.sql and action.sql.write) or bool(action.http and action.http.write)
            if is_write and action.idempotent is False:
                findings.append(
                    _warning(
                        "action.non_idempotent_write",
                        f"{object_path}.actions.{action_name}",
                        f"Write action {object_name}.{action_name} is non-idempotent.",
                        "Keep non-idempotent writes rare and ensure approval and user-facing wording are clear.",
                    )
                )

    return findings


def summarize_findings(findings: list[TBoxLintFinding]) -> dict[str, int]:
    """Return a compact severity summary for CLI and JSON output."""
    return {"warnings": sum(1 for finding in findings if finding.severity == "warning")}
