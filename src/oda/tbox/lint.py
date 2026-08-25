"""Deterministic quality linting for Oda T-Boxes.

Validation answers whether a T-Box is structurally legal and service-ready.
Linting answers whether the ontology may be harder for agents and authors to
use. Findings are warnings by default; they are intentionally not parser or
service-contract errors.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from ..rules.registry import walk_rule_template
from .model import TBox
from .rules import RuleDef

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

    referenced_rules = {dependency for rule in tbox.rules.values() for dependency in rule.uses.rules}
    for rule_name, rule in tbox.rules.items():
        rule_path = f"rules.{rule_name}"
        if not rule.aliases:
            findings.append(
                _warning(
                    "rule_missing_aliases",
                    rule_path,
                    f"Rule {rule_name!r} has no aliases.",
                    "Add alternate business terms for rule discovery.",
                )
            )

        implementation_objects, implementation_rules = _implementation_dependencies(rule)
        for object_type in sorted(set(rule.uses.object_types) - implementation_objects):
            findings.append(
                _warning(
                    "rule_declared_object_unused",
                    f"{rule_path}.uses.object_types",
                    f"Rule {rule_name!r} declares Object Type {object_type!r} but its implementation does not use it.",
                    "Remove the declaration or reference it from the deterministic implementation.",
                )
            )
        for dependency in sorted(set(rule.uses.rules) - implementation_rules):
            findings.append(
                _warning(
                    "rule_declared_dependency_unused",
                    f"{rule_path}.uses.rules",
                    f"Rule {rule_name!r} declares Rule dependency {dependency!r} but its implementation does not use it.",
                    "Remove the declaration or add a workflow Rule step.",
                )
            )
        for object_type in sorted(implementation_objects - set(rule.uses.object_types)):
            findings.append(
                _warning(
                    "rule_implementation_dependency_undeclared",
                    rule_path,
                    f"Rule {rule_name!r} implementation uses Object Type {object_type!r} without declaring it.",
                    "Add the Object Type to uses.object_types.",
                )
            )
        for dependency in sorted(implementation_rules - set(rule.uses.rules)):
            findings.append(
                _warning(
                    "rule_implementation_dependency_undeclared",
                    rule_path,
                    f"Rule {rule_name!r} implementation uses Rule {dependency!r} without declaring it.",
                    "Add the Rule to uses.rules.",
                )
            )
        if not rule.uses.object_types and not rule.uses.rules and rule_name not in referenced_rules:
            findings.append(
                _warning(
                    "rule_isolated",
                    rule_path,
                    f"Rule {rule_name!r} has no dependencies and no dependent Rules.",
                    "Connect the Rule to relevant Object Types or Rules when appropriate.",
                )
            )

    return findings


def _implementation_dependencies(rule: RuleDef) -> tuple[set[str], set[str]]:
    """Extract deterministic Rule dependencies from a Query or workflow structure."""
    objects: set[str] = set()
    rules: set[str] = set()
    implementation = rule.implementation
    if implementation is None:
        return objects, rules
    templates = [implementation.query] if implementation.query is not None else []
    if implementation.workflow is not None:
        for step in implementation.workflow.steps:
            if step.rule is not None:
                rules.add(step.rule)
            if step.query is not None:
                templates.append(step.query)
    for template in templates:
        assert template is not None
        for path, value in walk_rule_template(template):
            if path == ("select",) and isinstance(value, str):
                objects.add(value)
    return objects, rules


def summarize_findings(findings: list[TBoxLintFinding]) -> dict[str, int]:
    """Return a compact severity summary for CLI and JSON output."""
    return {"warnings": sum(1 for finding in findings if finding.severity == "warning")}
