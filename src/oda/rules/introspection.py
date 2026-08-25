"""Read-only, kind-aware discovery helpers for T-Box Rules."""

from __future__ import annotations

from dataclasses import dataclass
from ..context.recall.index import OntologyKind
from ..errors import OdaError
from ..tbox.model import TBox
from .registry import RuleRegistry


@dataclass(frozen=True)
class ResolvedConcept:
    kind: OntologyKind
    name: str


class RuleIntrospection:
    """The single collision-resolution point for discovery operations."""

    def __init__(self, tbox: TBox) -> None:
        self._tbox = tbox
        self._registry = RuleRegistry(tbox)

    def resolve(self, name: str, kind: OntologyKind | None = None) -> ResolvedConcept:
        if kind is not None and kind not in {"object_type", "rule"}:
            raise OdaError("validation_error", "kind must be object_type or rule")
        object_match = name in self._tbox.object_types
        rule_match = name in self._tbox.rules
        if kind is None:
            if object_match and rule_match:
                raise OdaError(
                    "ambiguous_concept",
                    f"concept {name!r} names both an object type and a rule",
                    details={"candidates": [
                        {"kind": "object_type", "name": name},
                        {"kind": "rule", "name": name},
                    ]},
                )
            if object_match:
                return ResolvedConcept("object_type", name)
            if rule_match:
                return ResolvedConcept("rule", name)
        elif kind == "object_type" and object_match:
            return ResolvedConcept("object_type", name)
        elif kind == "rule":
            try:
                return ResolvedConcept("rule", self._registry.resolve(name).name)
            except OdaError:
                pass
        raise OdaError("unknown_concept", f"unknown concept {name!r}")

    def expand_rule(
        self,
        name: str,
        snapshot_hash: str,
        backend_available: bool | None = None,
    ) -> dict:
        rule = self.resolve(name, "rule")
        definition = self._tbox.rules[rule.name]
        implementation = None
        if definition.implementation is not None:
            implementation = {
                "kind": "query" if definition.implementation.query is not None else "workflow",
                **definition.implementation.model_dump(
                    mode="json", by_alias=True, exclude_none=True
                ),
            }
        return {
            "concept": {
                "kind": "rule",
                "name": rule.name,
                "code": definition.code,
                "display_name": definition.display_name,
                "description": definition.description,
                "aliases": list(definition.aliases),
                "domains": list(definition.domains),
                "semantics": {
                    "subject": definition.subject,
                    "statement": definition.statement,
                    "outcome": definition.outcome.model_dump(mode="json"),
                },
                "inputs": {
                    key: value.model_dump(mode="json") for key, value in definition.inputs.items()
                },
                "constants": {
                    key: value.model_dump(mode="json") for key, value in definition.constants.items()
                },
                "dependencies": {
                    "subject": definition.subject,
                    "object_types": list(definition.uses.object_types),
                    "rules": list(definition.uses.rules),
                },
                "implementation_present": definition.implementation is not None,
                "evaluable": definition.implementation is not None,
                "implementation": implementation,
                "backend_available": backend_available,
                "snapshot_hash": snapshot_hash,
            }
        }

    def list_rules(self, domain: str | None = None) -> list[dict]:
        return [
            {
                "name": name,
                "kind": "rule",
                "domains": list(rule.domains),
                "description": rule.description,
            }
            for name, rule in self._tbox.rules.items()
            if domain is None or domain in rule.domains
        ]
