"""Compile executable T-Box Rules into backend-neutral RulePlans."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from ..abox.query.dsl import Query
from ..abox.query.errors import QueryError
from ..abox.query.validation import (
    query_output_paths,
    validate_property_path,
    validate_query_semantics,
)
from ..errors import OdaError
from ..tbox.model import TBox
from ..tbox.rules import RuleDef, RuleWorkflowScopeBinding
from .plan import DependencyRuleNode, QueryNode, RulePlan, RulePlanNode, SetNode
from .registry import RuleRegistry
from .templates import bind_rule_constants, bind_rule_values, bind_template


class RuleCompiler:
    """Validate and normalize deterministic Rule implementations."""

    def __init__(self, tbox: TBox) -> None:
        self.tbox = tbox
        self.registry = RuleRegistry(tbox)

    def validate_definition(self, rule_name: str) -> None:
        """Compile with fixed typed samples to prove the static definition."""
        reference = self.registry.resolve(rule_name)
        samples = {
            name: self._sample_value(definition.type, definition.values)
            for name, definition in reference.rule.inputs.items()
        }
        self.compile(reference.name, samples)

    def compile(
        self,
        rule_name: str,
        inputs: Mapping[str, Any],
        *,
        max_dependency_depth: int | None = None,
    ) -> RulePlan:
        reference = self.registry.resolve(rule_name)
        rule = reference.rule
        implementation = rule.implementation
        if implementation is None:
            raise OdaError(
                "rule_not_executable",
                f"rule {reference.name!r} has no deterministic implementation",
            )

        # Re-check the dependency graph for programmatically constructed T-Boxes.
        self.registry.dependency_order(
            reference.name,
            max_depth=(
                max(1, len(self.tbox.rules))
                if max_dependency_depth is None
                else max_dependency_depth
            ),
        )
        bound_inputs = bind_rule_values(rule, inputs)
        constants = bind_rule_constants(rule)
        self._validate_subject_key(rule)

        if implementation.query is not None:
            query = self._compile_query(reference.name, rule, implementation.query, bound_inputs, constants)
            bindings = implementation.result.scope_bindings
            if not isinstance(bindings, dict):
                raise OdaError(
                    "validation_error",
                    f"rule {reference.name!r} single-query scope_bindings must be a mapping",
                )
            scope = self._validate_scope_mapping(rule, query, bindings)
            self._validate_result_paths(
                query, implementation.result.subject_key, step_id="result"
            )
            nodes: tuple[RulePlanNode, ...] = (
                QueryNode(id="result", query=query, scope_bindings=scope),
            )
            result_step = "result"
            assessed_step = None
        else:
            workflow = implementation.workflow
            assert workflow is not None
            scope_by_step = self._validate_workflow_scope_bindings(
                rule,
                workflow.steps,
                implementation.result.scope_bindings,
                bound_inputs,
                constants,
            )
            declared_nodes: list[RulePlanNode] = []
            for step in workflow.steps:
                if step.query is not None:
                    query = self._compile_query(
                        reference.name,
                        rule,
                        step.query,
                        bound_inputs,
                        constants,
                    )
                    declared_nodes.append(
                        QueryNode(
                            id=step.id,
                            query=query,
                            scope_bindings=scope_by_step.get(step.id, ()),
                        )
                    )
                elif step.rule is not None:
                    dependency = self.registry.resolve(step.rule)
                    if dependency.rule.subject != rule.subject:
                        raise OdaError(
                            "validation_error",
                            f"workflow dependency {dependency.name!r} has incompatible subject "
                            f"{dependency.rule.subject!r}; expected {rule.subject!r}",
                        )
                    raw_dependency_inputs = bind_template(
                        step.inputs,
                        bound_inputs,
                        constants,
                    )
                    dependency_inputs = bind_rule_values(
                        dependency.rule,
                        raw_dependency_inputs,
                    )
                    declared_nodes.append(
                        DependencyRuleNode(
                            id=step.id,
                            rule=dependency.name,
                            inputs=dependency_inputs,
                        )
                    )
                else:
                    assert step.combine is not None
                    declared_nodes.append(
                        SetNode(
                            id=step.id,
                            operator=step.combine.operator,
                            inputs=tuple(step.combine.inputs),
                        )
                    )
            nodes = tuple(self._topological_order(declared_nodes))
            node_ids = {node.id for node in nodes}
            if workflow.result_step not in node_ids:
                raise OdaError(
                    "validation_error",
                    f"unknown workflow result step {workflow.result_step!r}",
                )
            if workflow.assessed_step is not None and workflow.assessed_step not in node_ids:
                raise OdaError(
                    "validation_error",
                    f"unknown workflow assessed step {workflow.assessed_step!r}",
                )
            result_step = workflow.result_step
            assessed_step = workflow.assessed_step
            self._validate_workflow_result_paths(
                nodes,
                result_step,
                assessed_step,
                implementation.result.subject_key,
            )

        return RulePlan(
            rule=reference.name,
            subject=rule.subject,
            subject_key_parts=tuple(self.tbox.object_types[rule.subject].key_parts),
            nodes=nodes,
            result_step=result_step,
            assessed_step=assessed_step,
            result_binding=implementation.result,
            bound_inputs=bound_inputs,
            outcome=rule.outcome,
        )

    def _compile_query(
        self,
        rule_name: str,
        rule: RuleDef,
        template: Mapping[str, Any],
        inputs: Mapping[str, Any],
        constants: Mapping[str, Any],
    ) -> Query:
        bound = bind_template(template, inputs, constants)
        try:
            query = Query.model_validate(bound)
        except ValidationError as exc:
            raise OdaError(
                "validation_error",
                f"rule {rule_name!r} contains an invalid Query DSL template: {exc}",
            ) from exc
        if query.select not in rule.uses.object_types:
            raise OdaError(
                "validation_error",
                f"rule {rule_name!r} Query select {query.select!r} must be declared in uses.object_types",
            )
        validate_query_semantics(self.tbox, query)
        return query

    def _validate_subject_key(self, rule: RuleDef) -> None:
        implementation = rule.implementation
        assert implementation is not None
        expected = set(self.tbox.object_types[rule.subject].key_parts)
        actual = set(implementation.result.subject_key)
        if actual != expected:
            raise OdaError(
                "validation_error",
                f"result subject_key keys must exactly cover subject key {sorted(expected)!r}",
            )

    def _validate_scope_mapping(
        self,
        rule: RuleDef,
        query: Query,
        bindings: Mapping[str, str],
    ) -> tuple[tuple[str, str], ...]:
        expected = set(self.tbox.object_types[rule.subject].key_parts)
        for subject_key, target in bindings.items():
            if subject_key not in expected:
                raise OdaError(
                    "validation_error",
                    f"scope binding subject key {subject_key!r} is not part of "
                    f"{sorted(expected)!r}",
                )
            self._validate_scope_path(query, target)
        return tuple(bindings.items())

    def _validate_workflow_scope_bindings(
        self,
        rule: RuleDef,
        steps: list[Any],
        bindings: dict[str, str] | list[RuleWorkflowScopeBinding],
        inputs: Mapping[str, Any],
        constants: Mapping[str, Any],
    ) -> dict[str, tuple[tuple[str, str], ...]]:
        if not isinstance(bindings, list):
            raise OdaError(
                "validation_error",
                "workflow scope_bindings must be a list",
            )
        step_by_id = {step.id: step for step in steps}
        expected_keys = set(self.tbox.object_types[rule.subject].key_parts)
        collected: dict[str, list[tuple[str, str]]] = {}
        for binding in bindings:
            step = step_by_id.get(binding.step)
            if step is None:
                raise OdaError(
                    "validation_error",
                    f"unknown scope step {binding.step!r}",
                )
            if step.query is None:
                raise OdaError(
                    "validation_error",
                    f"scope step {binding.step!r} must be a query step",
                )
            if binding.subject_key not in expected_keys:
                raise OdaError(
                    "validation_error",
                    f"scope binding subject key {binding.subject_key!r} is not part of "
                    f"{sorted(expected_keys)!r}",
                )
            query = self._compile_query(
                "<scope-validation>",
                rule,
                step.query,
                inputs,
                constants,
            )
            self._validate_scope_path(query, binding.to_filter)
            collected.setdefault(binding.step, []).append(
                (binding.subject_key, binding.to_filter)
            )

        return {step: tuple(pairs) for step, pairs in collected.items()}

    def _validate_scope_path(self, query: Query, path: str) -> None:
        try:
            validate_property_path(self.tbox, query.select, path)
        except QueryError as exc:
            raise OdaError(
                "validation_error",
                f"invalid scope filter path {path!r}: {exc.message}",
            ) from exc

    def _validate_result_paths(
        self,
        query: Query,
        bindings: Mapping[str, str],
        *,
        step_id: str,
    ) -> None:
        outputs = query_output_paths(self.tbox, query)
        for path in bindings.values():
            if path not in outputs:
                raise OdaError(
                    "validation_error",
                    f"Rule Query step {step_id!r} does not output result binding "
                    f"path {path!r}",
                )

    def _validate_workflow_result_paths(
        self,
        nodes: tuple[RulePlanNode, ...],
        result_step: str,
        assessed_step: str | None,
        bindings: Mapping[str, str],
    ) -> None:
        by_id = {node.id: node for node in nodes}
        validated: set[str] = set()

        def validate_queries(step_id: str) -> None:
            node = by_id[step_id]
            if isinstance(node, QueryNode):
                if node.id not in validated:
                    self._validate_result_paths(
                        node.query,
                        bindings,
                        step_id=node.id,
                    )
                    validated.add(node.id)
                return
            if isinstance(node, SetNode):
                for input_id in node.inputs:
                    validate_queries(input_id)

        validate_queries(result_step)
        if assessed_step is not None:
            validate_queries(assessed_step)

    def _topological_order(self, nodes: list[RulePlanNode]) -> list[RulePlanNode]:
        by_id = {node.id: node for node in nodes}
        declaration_index = {node.id: index for index, node in enumerate(nodes)}
        dependencies: dict[str, set[str]] = {}
        for node in nodes:
            refs = set(node.inputs) if isinstance(node, SetNode) else set()
            unknown = refs - set(by_id)
            if unknown:
                raise OdaError(
                    "validation_error",
                    f"set step {node.id!r} references unknown input(s) {sorted(unknown)!r}",
                )
            dependencies[node.id] = refs

        ordered: list[RulePlanNode] = []
        completed: set[str] = set()
        while len(ordered) < len(nodes):
            ready = [
                node
                for node in nodes
                if node.id not in completed and dependencies[node.id] <= completed
            ]
            if not ready:
                remaining = sorted(set(by_id) - completed, key=declaration_index.__getitem__)
                raise OdaError(
                    "validation_error",
                    f"workflow dependency cycle involving {remaining!r}",
                )
            node = min(ready, key=lambda candidate: declaration_index[candidate.id])
            ordered.append(node)
            completed.add(node.id)
        return ordered

    @staticmethod
    def _sample_value(scalar_type: str, values: list[str] | None) -> Any:
        samples: dict[str, Any] = {
            "string": "sample",
            "int": 0,
            "float": 0.0,
            "decimal": Decimal("0"),
            "boolean": False,
            "date": date(1970, 1, 1),
            "datetime": datetime(1970, 1, 1),
            "time": time(0, 0),
            "uuid": UUID(int=0),
            "json": {},
        }
        if scalar_type == "enum":
            assert values
            return values[0]
        return samples[scalar_type]


__all__ = ["RuleCompiler"]
