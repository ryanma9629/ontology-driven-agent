"""Canonical lookup and structural validation for semantic Rules."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Mapping

from ..errors import OdaError

if TYPE_CHECKING:
    from ..tbox.model import TBox
    from ..tbox.rules import RuleDef


@dataclass(frozen=True)
class RuleReference:
    """A Rule paired with its canonical T-Box mapping name."""

    name: str
    rule: "RuleDef"


class RuleRegistry:
    """Immutable canonical-name and optional business-code Rule indexes."""

    def __init__(self, tbox: TBox) -> None:
        by_name = {name: RuleReference(name, rule) for name, rule in tbox.rules.items()}
        self._by_name: Mapping[str, RuleReference] = MappingProxyType(by_name)
        self._by_code: Mapping[str, RuleReference] = MappingProxyType(
            {
                reference.rule.code: reference
                for reference in by_name.values()
                if reference.rule.code is not None
            }
        )

    def resolve(self, name_or_code: str) -> RuleReference:
        reference = self._by_name.get(name_or_code) or self._by_code.get(name_or_code)
        if reference is None:
            raise OdaError("unknown_rule", f"unknown rule {name_or_code!r}")
        return reference


def validate_rule_references(tbox: TBox) -> list[str]:
    """Return deterministic validation errors for Rule metadata."""
    errors: list[str] = []
    codes: dict[str, str] = {}

    for name, rule in tbox.rules.items():
        path = f"rules.{name}"
        if rule.code is not None:
            previous = codes.setdefault(rule.code, name)
            if previous != name:
                errors.append(
                    f"{path}.code: duplicate rule code {rule.code!r} also used by {previous!r}"
                )
        for domain in rule.domains:
            if domain not in tbox.domains:
                errors.append(f"{path}.domains: unknown domain {domain!r}")

    return errors


__all__ = ["RuleReference", "RuleRegistry", "validate_rule_references"]
