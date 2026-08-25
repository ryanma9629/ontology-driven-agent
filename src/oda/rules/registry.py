"""Canonical Rule lookup and deterministic dependency validation."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Iterator, Mapping

from ..errors import OdaError
if TYPE_CHECKING:
    from ..tbox.model import TBox
    from ..tbox.rules import RuleDef


@dataclass(frozen=True)
class RuleReference:
    """A Rule paired with its canonical T-Box mapping name."""

    name: str
    rule: "RuleDef"


def walk_rule_template(value: Any) -> Iterator[tuple[tuple[str, ...], Any]]:
    """Yield scalar template values with their structural paths, in source order."""
    if isinstance(value, dict):
        for key, child in value.items():
            for path, leaf in walk_rule_template(child):
                yield (str(key), *path), leaf
    elif isinstance(value, list):
        for index, child in enumerate(value):
            for path, leaf in walk_rule_template(child):
                yield (str(index), *path), leaf
    else:
        yield (), value


class RuleRegistry:
    """Immutable canonical-name and business-code Rule indexes."""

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

    def dependency_order(self, root: str, max_depth: int) -> list[str]:
        """Return dependencies before dependants in a deterministic DFS order."""
        root_name = self.resolve(root).name
        ordered: list[str] = []
        visited: set[str] = set()
        visiting: list[str] = []

        def visit(name: str, depth: int) -> None:
            if name in visiting:
                cycle = visiting[visiting.index(name) :] + [name]
                raise OdaError("rule_dependency_cycle", f"rule dependency cycle: {' -> '.join(cycle)}")
            if name in visited:
                return
            if depth > max_depth:
                raise OdaError(
                    "validation_error",
                    f"rule dependency depth exceeds maximum {max_depth}: {' -> '.join(visiting + [name])}",
                )
            visiting.append(name)
            for dependency in sorted(self._by_name[name].rule.uses.rules):
                self.resolve(dependency)
                visit(dependency, depth + 1)
            visiting.pop()
            visited.add(name)
            ordered.append(name)

        visit(root_name, 0)
        return ordered

    def used_by(self, rule_name: str) -> list[str]:
        self.resolve(rule_name)
        return sorted(
            name for name, reference in self._by_name.items() if rule_name in reference.rule.uses.rules
        )


def validate_rule_references(tbox: TBox) -> list[str]:
    """Return deterministic static Rule reference and graph validation errors."""
    errors: list[str] = []
    names = set(tbox.rules)
    codes: dict[str, str] = {}

    for name, rule in tbox.rules.items():
        path = f"rules.{name}"
        if rule.code is not None:
            previous = codes.setdefault(rule.code, name)
            if previous != name:
                errors.append(f"{path}.code: duplicate rule code {rule.code!r} also used by {previous!r}")
        for domain in rule.domains:
            if domain not in tbox.domains:
                errors.append(f"{path}.domains: unknown domain {domain!r}")
        if rule.subject not in tbox.object_types:
            errors.append(f"{path}.subject: unknown subject object type {rule.subject!r}")
        for object_type in rule.uses.object_types:
            if object_type not in tbox.object_types:
                errors.append(f"{path}.uses.object_types: unknown object type {object_type!r}")
        for dependency in rule.uses.rules:
            if dependency not in names:
                errors.append(f"{path}.uses.rules: unknown rule {dependency!r}")

        implementation = rule.implementation
        if implementation is None:
            continue
        subject = tbox.object_types.get(rule.subject)
        if subject is not None and set(implementation.result.subject_key) != set(subject.key_parts):
            errors.append(
                f"{path}.implementation.result.subject_key: keys must exactly cover subject key {subject.key_parts!r}"
            )
        workflow = implementation.workflow
        if workflow is None:
            continue
        step_ids = {step.id for step in workflow.steps}
        for step in workflow.steps:
            step_path = f"{path}.implementation.workflow.steps.{step.id}"
            if step.rule is not None and step.rule not in rule.uses.rules:
                errors.append(f"{step_path}: workflow rule step {step.rule!r} is not declared in uses.rules")
            if step.rule is not None and (referenced_rule := tbox.rules.get(step.rule)) is not None:
                for input_name in step.inputs:
                    if input_name not in referenced_rule.inputs:
                        errors.append(
                            f"{step_path}.inputs.{input_name}: unknown workflow rule input "
                            f"{input_name!r} for Rule {step.rule!r}"
                        )
            if step.query is not None:
                selected = step.query.get("select")
                if isinstance(selected, str) and selected not in rule.uses.object_types:
                    errors.append(
                        f"{step_path}: workflow query select {selected!r} is not declared in uses.object_types"
                    )
            if step.combine is not None:
                for input_id in step.combine.inputs:
                    if input_id not in step_ids:
                        errors.append(f"{step_path}: unknown combine input {input_id!r}")
        if workflow.result_step not in step_ids:
            errors.append(f"{path}.implementation.workflow.result_step: unknown result_step {workflow.result_step!r}")
        if workflow.assessed_step is not None and workflow.assessed_step not in step_ids:
            errors.append(
                f"{path}.implementation.workflow.assessed_step: unknown assessed_step {workflow.assessed_step!r}"
            )

        edges = {
            step.id: list(step.combine.inputs) if step.combine is not None else [] for step in workflow.steps
        }
        _append_cycle_errors(edges, f"{path}.implementation.workflow", errors)

    dependencies = {name: list(rule.uses.rules) for name, rule in tbox.rules.items()}
    _append_cycle_errors(dependencies, "rules", errors)
    return errors


def _append_cycle_errors(edges: dict[str, list[str]], path: str, errors: list[str]) -> None:
    visited: set[str] = set()
    visiting: list[str] = []

    def visit(node: str) -> bool:
        if node in visiting:
            cycle = visiting[visiting.index(node) :] + [node]
            errors.append(f"{path}: dependency cycle {' -> '.join(cycle)}")
            return True
        if node in visited:
            return False
        visiting.append(node)
        for dependency in edges[node]:
            if dependency in edges and visit(dependency):
                return True
        visiting.pop()
        visited.add(node)
        return False

    for node in sorted(edges):
        if visit(node):
            return
