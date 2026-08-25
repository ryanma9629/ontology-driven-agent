"""Deterministic runtime evaluation for executable Rule plans."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import time as clock
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

from ..abox.backends.base import RulePlanOptimizer
from ..errors import OdaError
from ..runtime.metrics import get_metrics
from ..tbox.model import ScalarType, TBox
from .compiler import RuleCompiler
from .plan import DependencyRuleNode, QueryNode, RulePlan, SetNode
from .results import SubjectKey

DecisionState = Literal["matched", "not_matched", "indeterminate"]


@dataclass(frozen=True)
class RuleEvidence:
    step: str
    ref: dict[str, Any]


@dataclass(frozen=True)
class RuleMatch:
    subject: dict[str, Any]
    values: dict[str, Any]
    evidence: tuple[RuleEvidence, ...]


@dataclass
class RuleStepResult:
    records: dict[SubjectKey, RuleMatch]
    assessed: set[SubjectKey]
    complete: bool


@dataclass
class RuleBudget:
    maximum: int
    used: int = 0
    max_steps: int = 12
    steps: int = 0
    deadline: float = float("inf")
    rule: str = ""
    current_step: str = "evaluation"


_KEY_ADAPTERS: dict[ScalarType, TypeAdapter[Any]] = {
    scalar_type: TypeAdapter(python_type)
    for scalar_type, python_type in {
        "string": str,
        "int": int,
        "float": float,
        "decimal": Decimal,
        "boolean": bool,
        "date": date,
        "datetime": datetime,
        "time": time,
        "uuid": UUID,
        "enum": str,
        "json": Any,
    }.items()
}


class RuleEvaluator:
    """Compile and evaluate deterministic Rule plans."""

    def __init__(
        self,
        tbox: TBox,
        snapshot_hash: str,
        query_runner: Callable[..., dict[str, Any]],
        *,
        max_steps: int = 12,
        max_dependency_depth: int = 5,
        max_subjects_per_call: int = 1000,
        max_intermediate_rows: int = 10_000,
        max_matches_per_page: int = 500,
        timeout_seconds: float = 30.0,
        optimizer: RulePlanOptimizer | None = None,
        emit: Callable[..., None] | None = None,
    ) -> None:
        self.tbox = tbox
        self.snapshot_hash = snapshot_hash
        self._query_runner = query_runner
        self._compiler = RuleCompiler(tbox)
        self._max_steps = max_steps
        self._max_dependency_depth = max_dependency_depth
        self._max_subjects_per_call = max_subjects_per_call
        self._max_intermediate_rows = max_intermediate_rows
        self._max_matches_per_page = max_matches_per_page
        self._timeout_seconds = timeout_seconds
        self._optimizer = optimizer
        self._emit = emit

    def readiness_summary(self) -> dict[str, int | str]:
        """Compile Rule declarations without querying the A-Box.

        The backend-neutral evaluator is the execution fallback.  An optional
        optimizer declining a plan therefore does not make that plan
        unavailable.
        """
        semantic_only = 0
        declared_executable = 0
        backend_available = 0
        backend_unavailable = 0
        for name, definition in self.tbox.rules.items():
            if definition.implementation is None:
                semantic_only += 1
                continue
            declared_executable += 1
            if not self.backend_available(name):
                backend_unavailable += 1
            else:
                backend_available += 1
        return {
            "total": len(self.tbox.rules),
            "semantic_only": semantic_only,
            "declared_executable": declared_executable,
            "backend_available": backend_available,
            "backend_unavailable": backend_unavailable,
            "status": "degraded" if backend_unavailable else "ok",
        }

    def backend_available(self, rule: str) -> bool | None:
        """Return static fallback capability without querying the A-Box."""
        definition = self.tbox.rules[rule]
        if definition.implementation is None:
            return None
        try:
            samples = {
                input_name: self._compiler._sample_value(input_def.type, input_def.values)
                for input_name, input_def in definition.inputs.items()
            }
            self._compiler.compile(rule, samples)
        except Exception:
            return False
        return True

    def evaluate(
        self,
        rule: str,
        inputs: Mapping[str, Any],
        subjects: Sequence[Mapping[str, Any]] | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        include_evidence: bool = True,
        explain: bool = False,
    ) -> dict[str, Any]:
        started = clock.monotonic()
        budget = RuleBudget(
            maximum=self._max_intermediate_rows,
            max_steps=self._max_steps,
            deadline=started + self._timeout_seconds,
            rule=rule,
        )
        self._trace("rule_evaluation_started", rule=rule)
        status = "success"
        matches = 0
        try:
            try:
                plan = self._compiler.compile(
                    rule,
                    inputs,
                    max_dependency_depth=self._max_dependency_depth,
                )
            except OdaError as exc:
                if (
                    exc.code == "validation_error"
                    and "rule dependency depth exceeds maximum" in exc.message
                ):
                    raise self._incomplete(
                        budget,
                        "evaluation",
                        "dependency_depth",
                        exc.message,
                    ) from exc
                raise
            self._check_deadline(budget, "evaluation")
            self._trace("rule_plan_compiled", rule=plan.rule, steps=len(plan.nodes))

            page_limit = self._validate_page_limit(limit, budget)
            normalized_subjects = self._normalize_subjects(
                plan.subject, plan.subject_key_parts, subjects
            )
            if (
                normalized_subjects is not None
                and len(normalized_subjects) > self._max_subjects_per_call
            ):
                raise self._incomplete(
                    budget,
                    "evaluation",
                    "subject_count",
                    "Rule subject count exceeded the per-call budget",
                )
            if normalized_subjects is not None and cursor is not None:
                raise OdaError(
                    "rule_scope_invalid",
                    "Rule cursors are valid only for unscoped match pagination",
                )

            definition = self.tbox.rules[plan.rule]
            fingerprint = self._fingerprint(
                plan.rule,
                plan.bound_inputs,
                normalized_subjects,
                definition.implementation.model_dump(mode="json", by_alias=True),
            )
            offset = self._decode_cursor(cursor, fingerprint)
            if (
                self._optimizer is not None
                and normalized_subjects is None
                and not include_evidence
                and not explain
                and self._optimizer.supports(plan, include_evidence=False)
            ):
                self._check_deadline(budget, "optimizer")
                for node in plan.nodes:
                    self._enter_step(budget, node.id, _node_type(node))
                    self._trace(
                        "rule_step_started",
                        rule=budget.rule,
                        step=node.id,
                        step_type=_node_type(node),
                    )
                evaluation = self._optimizer.execute(plan, budget)
                self._check_deadline(budget, "optimizer")
                if not evaluation.complete:
                    raise self._incomplete(
                        budget,
                        plan.result_step,
                        "optimizer_incomplete",
                        "Rule optimizer returned an incomplete result",
                    )
                for node in plan.nodes:
                    self._trace(
                        "rule_step_finished",
                        rule=budget.rule,
                        step=node.id,
                        step_type=_node_type(node),
                        matches=(len(evaluation.records) if node.id == plan.result_step else 0),
                        complete=True,
                    )
                explanation_steps: list[dict[str, Any]] = []
            else:
                evaluation, explanation_steps = self._execute_plan(
                    plan,
                    normalized_subjects,
                    budget,
                    depth=0,
                )
            records = evaluation.records

            response: dict[str, Any] = {
                "rule": plan.rule,
                "snapshot_hash": self.snapshot_hash,
                "evaluation_fingerprint": fingerprint,
                "inputs": _json_value(plan.bound_inputs),
                "outcome": plan.outcome.model_dump(mode="json"),
                "subject_key": list(plan.subject_key_parts),
            }
            if normalized_subjects is None:
                ordered = sorted(records.items(), key=lambda item: _subject_sort_key(item[0]))
                end = offset + page_limit
                response["matches"] = [
                    self._match_payload(match, include_evidence)
                    for _, match in ordered[offset:end]
                ]
                matches = len(response["matches"])
                next_offset = min(end, len(ordered))
                response["next_cursor"] = (
                    self._encode_cursor(fingerprint, next_offset)
                    if next_offset < len(ordered)
                    else None
                )
            else:
                decisions: list[dict[str, Any]] = []
                for subject in normalized_subjects:
                    key = _subject_key_from_values(plan.subject_key_parts, subject)
                    match = records.get(key)
                    if match is None and key not in evaluation.assessed:
                        decision: dict[str, Any] = {
                            "subject": _json_value(subject),
                            "state": "indeterminate",
                            "values": {},
                        }
                        if include_evidence:
                            decision["evidence"] = []
                    elif match is None:
                        decision = {
                            "subject": _json_value(subject),
                            "state": "not_matched",
                            "values": {},
                        }
                        if include_evidence:
                            decision["evidence"] = []
                    else:
                        decision = {
                            "state": "matched",
                            **self._match_payload(match, include_evidence),
                        }
                    decisions.append(decision)
                response["decisions"] = decisions
                matches = sum(item["state"] == "matched" for item in decisions)

            if explain:
                response["explanation"] = {"steps": explanation_steps}
            return response
        except OdaError as exc:
            status = "incomplete" if exc.code == "rule_evaluation_incomplete" else "error"
            if status == "incomplete":
                details = dict(exc.details or {})
                details.setdefault("rule", rule)
                details.setdefault("rule_step", "evaluation")
                details.setdefault("reason", "incomplete")
                exc.details = details
                reason = (exc.details or {}).get("reason", "incomplete")
                get_metrics().inc("oda_rule_evaluation_incomplete_total", reason=reason)
            raise
        except Exception:
            status = "error"
            raise
        finally:
            duration = clock.monotonic() - started
            metrics = get_metrics()
            metrics.inc("oda_rule_evaluations_total", status=status)
            metrics.observe("oda_rule_evaluation_duration_seconds", duration, status=status)
            if status == "success":
                metrics.inc("oda_rule_matches_total", value=matches)
            self._trace(
                "rule_evaluation_finished",
                rule=rule,
                rule_step=budget.current_step,
                status=status,
                matches=matches,
                duration_seconds=duration,
            )

    def _execute_plan(
        self,
        plan: RulePlan,
        subjects: list[dict[str, Any]] | None,
        budget: RuleBudget,
        *,
        depth: int,
    ) -> tuple[RuleStepResult, list[dict[str, Any]]]:
        if depth > self._max_dependency_depth:
            raise self._incomplete(
                budget,
                "evaluation",
                "dependency_depth",
                f"rule dependency depth exceeds maximum {self._max_dependency_depth}",
            )

        results: dict[str, RuleStepResult] = {}
        explanation: list[dict[str, Any]] = []
        for node in plan.nodes:
            self._enter_step(budget, node.id, _node_type(node))
            self._trace("rule_step_started", rule=budget.rule, step=node.id, step_type=_node_type(node))
            if isinstance(node, QueryNode):
                records, query_count = self._execute_query_node(
                    node,
                    plan.subject,
                    plan.subject_key_parts,
                    plan.result_binding.subject_key,
                    subjects,
                    budget,
                )
                result = RuleStepResult(records, set(records), True)
                explanation.append(
                    {
                        "id": node.id,
                        "type": "query",
                        "queries": query_count,
                        "matches": len(records),
                        "complete": True,
                    }
                )
            elif isinstance(node, DependencyRuleNode):
                dependency = self._compiler.compile(node.rule, node.inputs)
                if dependency.subject != plan.subject:
                    raise OdaError(
                        "validation_error",
                        f"workflow dependency {dependency.rule!r} has incompatible subject "
                        f"{dependency.subject!r}; expected {plan.subject!r}",
                    )
                result, _ = self._execute_plan(
                    dependency,
                    subjects,
                    budget,
                    depth=depth + 1,
                )
                explanation.append(
                    {
                        "id": node.id,
                        "type": "rule",
                        "rule": node.rule,
                        "matches": len(result.records),
                        "complete": result.complete,
                    }
                )
            else:
                input_results = [results[input_id] for input_id in node.inputs]
                result = self._execute_set_node(node, input_results)
                explanation.append(
                    {
                        "id": node.id,
                        "type": "set",
                        "operator": node.operator,
                        "matches": len(result.records),
                        "complete": result.complete,
                    }
                )
            if not isinstance(node, QueryNode):
                self._account_rows(budget, node.id, len(result.records))
            results[node.id] = result
            self._check_deadline(budget, node.id)
            self._trace(
                "rule_step_finished",
                rule=budget.rule,
                step=node.id,
                step_type=_node_type(node),
                matches=len(result.records),
                complete=result.complete,
            )

        final = results[plan.result_step]
        assessed = (
            results[plan.assessed_step].assessed
            if plan.assessed_step is not None
            else set(final.records)
        )
        return (
            RuleStepResult(final.records, set(assessed), final.complete),
            explanation,
        )

    @staticmethod
    def _execute_set_node(
        node: SetNode,
        inputs: list[RuleStepResult],
    ) -> RuleStepResult:
        key_sets = [set(result.records) for result in inputs]
        if node.operator == "all_of":
            keys = set.intersection(*key_sets)
        elif node.operator == "any_of":
            keys = set.union(*key_sets)
        else:
            keys = key_sets[0].difference(*key_sets[1:])

        records: dict[SubjectKey, RuleMatch] = {}
        for key in sorted(keys, key=_subject_sort_key):
            sources = [result.records[key] for result in inputs if key in result.records]
            subject = sources[0].subject
            evidence_sources = sources[:1] if node.operator == "exclude" else sources
            evidence: list[RuleEvidence] = []
            seen: set[str] = set()
            for source in evidence_sources:
                for item in source.evidence:
                    identity = _canonical_json({"step": item.step, "ref": item.ref})
                    if identity in seen:
                        continue
                    seen.add(identity)
                    evidence.append(item)
            records[key] = RuleMatch(dict(subject), {}, tuple(evidence))
        return RuleStepResult(
            records=records,
            assessed=set(records),
            complete=all(result.complete for result in inputs),
        )

    def _validate_page_limit(self, limit: int | None, budget: RuleBudget) -> int:
        if limit is None:
            return self._max_matches_per_page
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise OdaError("rule_scope_invalid", "limit must be a positive integer")
        if limit > self._max_matches_per_page:
            raise self._incomplete(
                budget,
                "evaluation",
                "page_size",
                "Rule page size exceeded the per-page budget",
            )
        return limit

    @staticmethod
    def _validate_limit(limit: int | None) -> int | None:
        if limit is None:
            return None
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise OdaError("rule_scope_invalid", "limit must be a positive integer")
        return limit

    def _enter_step(self, budget: RuleBudget, step: str, step_type: str) -> None:
        budget.current_step = step
        self._check_deadline(budget, step)
        if budget.steps >= budget.max_steps:
            raise self._incomplete(
                budget,
                step,
                "step_count",
                "Rule evaluation exceeded the step budget",
            )
        budget.steps += 1
        get_metrics().inc("oda_rule_evaluation_steps_total", step_type=step_type)

    def _check_deadline(self, budget: RuleBudget, step: str) -> None:
        if clock.monotonic() >= budget.deadline:
            raise self._incomplete(
                budget,
                step,
                "timeout",
                "Rule evaluation exceeded the wall-clock timeout",
            )

    def _account_rows(self, budget: RuleBudget, step: str, count: int) -> None:
        if budget.used + count > budget.maximum:
            raise self._incomplete(
                budget,
                step,
                "intermediate_rows",
                "Rule evaluation exceeded the intermediate row budget",
            )
        budget.used += count

    @staticmethod
    def _incomplete(
        budget: RuleBudget,
        step: str,
        reason: str,
        message: str,
    ) -> OdaError:
        return OdaError(
            "rule_evaluation_incomplete",
            message,
            details={"rule": budget.rule, "rule_step": step, "reason": reason},
        )

    def _trace(self, kind: str, **payload: Any) -> None:
        if self._emit is not None:
            self._emit(kind, **payload)

    def _normalize_subjects(
        self,
        subject_type: str,
        key_parts: tuple[str, ...],
        subjects: Sequence[Mapping[str, Any]] | None,
    ) -> list[dict[str, Any]] | None:
        if subjects is None:
            return None
        if isinstance(subjects, (str, bytes, Mapping)) or not isinstance(
            subjects, Sequence
        ):
            raise OdaError(
                "rule_scope_invalid", "subjects must be a sequence of key objects"
            )

        expected = set(key_parts)
        object_type = self.tbox.object_types[subject_type]
        normalized: list[dict[str, Any]] = []
        for index, subject in enumerate(subjects):
            if not isinstance(subject, Mapping) or set(subject) != expected:
                actual = sorted(map(str, subject)) if isinstance(subject, Mapping) else []
                raise OdaError(
                    "rule_scope_invalid",
                    f"subject {index} keys must exactly match {sorted(expected)!r}; got {actual!r}",
                )
            item: dict[str, Any] = {}
            for part in key_parts:
                definition = object_type.properties[part]
                try:
                    value = _KEY_ADAPTERS[definition.type].validate_python(subject[part])
                except ValidationError as exc:
                    raise OdaError(
                        "rule_scope_invalid",
                        f"subject {index} key {part!r} is invalid for type {definition.type!r}",
                    ) from exc
                if definition.type == "enum":
                    values = {entry.value for entry in definition.values or []}
                    if value not in values:
                        raise OdaError(
                            "rule_scope_invalid",
                            f"subject {index} key {part!r} is not an allowed enum value",
                        )
                try:
                    hash(value)
                except TypeError as exc:
                    raise OdaError(
                        "rule_scope_invalid",
                        f"subject {index} key {part!r} must be a scalar value",
                    ) from exc
                item[part] = value
            normalized.append(item)
        return normalized

    def _execute_query_node(
        self,
        node: QueryNode,
        subject_type: str,
        key_parts: tuple[str, ...],
        result_bindings: Mapping[str, str],
        subjects: list[dict[str, Any]] | None,
        budget: RuleBudget,
    ) -> tuple[dict[SubjectKey, RuleMatch], int]:
        base_query = node.query.model_dump(
            mode="python", by_alias=True, exclude_none=True
        )
        queries: list[tuple[dict[str, Any], set[SubjectKey] | None]] = []
        if subjects is None:
            queries.append((base_query, None))
        else:
            scope_bindings = dict(node.scope_bindings)
            if set(scope_bindings) != set(key_parts):
                raise OdaError(
                    "rule_scope_invalid",
                    "the Rule does not declare scope bindings for every subject key part",
                )
            collisions = sorted(set(base_query["where"]) & set(scope_bindings.values()))
            if collisions:
                raise OdaError(
                    "rule_scope_invalid",
                    f"scope binding path(s) already constrained by authored where: {collisions!r}",
                )
            if not subjects:
                return {}, 0
            if len(key_parts) == 1:
                part = key_parts[0]
                query = deepcopy_mapping(base_query)
                query["where"][scope_bindings[part]] = {
                    "$in": [subject[part] for subject in subjects]
                }
                requested = {
                    _subject_key_from_values(key_parts, subject) for subject in subjects
                }
                queries.append((query, requested))
            else:
                for subject in subjects:
                    query = deepcopy_mapping(base_query)
                    for part in key_parts:
                        query["where"][scope_bindings[part]] = subject[part]
                    queries.append(
                        (query, {_subject_key_from_values(key_parts, subject)})
                    )

        candidates: list[tuple[SubjectKey, str, RuleMatch]] = []
        query_count = 0
        for query, requested in queries:
            query_cursor: str | None = None
            seen_cursors: set[str] = set()
            while True:
                self._check_deadline(budget, node.id)
                response = (
                    self._query_runner(query, include_refs=True)
                    if query_cursor is None
                    else self._query_runner(
                        query, query_cursor, include_refs=True
                    )
                )
                query_count += 1
                self._check_deadline(budget, node.id)
                if not isinstance(response, Mapping):
                    raise self._incomplete(
                        budget,
                        node.id,
                        "invalid_response",
                        "query step returned an invalid response",
                    )
                items = response.get("items")
                if not isinstance(items, list):
                    raise self._incomplete(
                        budget,
                        node.id,
                        "invalid_response",
                        "query step did not return an item list",
                    )
                self._account_rows(budget, node.id, len(items))
                response_ref = response.get("ref")
                for row in items:
                    if not isinstance(row, Mapping):
                        raise self._incomplete(
                            budget,
                            node.id,
                            "invalid_response",
                            "query step returned a non-object row",
                        )
                    match, key = self._bind_match(
                        node.id,
                        subject_type,
                        key_parts,
                        result_bindings,
                        row,
                        response_ref,
                        budget,
                    )
                    if requested is not None and key not in requested:
                        continue
                    candidates.append((key, _match_sort_key(match), match))

                truncated = bool(
                    response.get("truncated")
                    or response.get("truncation_reasons")
                    or response.get("truncation_reason")
                )
                if not truncated:
                    break
                next_cursor = response.get("next_cursor")
                if (
                    not isinstance(next_cursor, str)
                    or not next_cursor
                    or next_cursor in seen_cursors
                ):
                    raise self._incomplete(
                        budget,
                        node.id,
                        "truncated_intermediate",
                        f"Rule query step {node.id!r} returned a truncated intermediate result",
                    )
                if budget.used >= budget.maximum:
                    raise self._incomplete(
                        budget,
                        node.id,
                        "intermediate_rows",
                        f"Rule query step {node.id!r} exhausted the intermediate row budget",
                    )
                seen_cursors.add(next_cursor)
                query_cursor = next_cursor
        records: dict[SubjectKey, RuleMatch] = {}
        for key, _, match in sorted(
            candidates,
            key=lambda candidate: (_subject_sort_key(candidate[0]), candidate[1]),
        ):
            records.setdefault(key, match)
        return records, query_count

    def _bind_match(
        self,
        step: str,
        subject_type: str,
        key_parts: tuple[str, ...],
        result_bindings: Mapping[str, str],
        row: Mapping[str, Any],
        response_ref: Any,
        budget: RuleBudget,
    ) -> tuple[RuleMatch, SubjectKey]:
        subject: dict[str, Any] = {}
        try:
            for part in key_parts:
                raw_value = _resolve_result_path(row, result_bindings[part])
                definition = self.tbox.object_types[subject_type].properties[part]
                subject[part] = _KEY_ADAPTERS[definition.type].validate_python(
                    raw_value
                )
        except (KeyError, TypeError, ValidationError) as exc:
            raise self._incomplete(
                budget,
                step,
                "invalid_response",
                f"query result has an invalid subject key binding for {part!r}",
            ) from exc
        key = _subject_key_from_values(key_parts, subject)
        values = {name: value for name, value in row.items() if name != "ref"}
        ref = row.get("ref", response_ref)
        evidence: tuple[RuleEvidence, ...] = ()
        if isinstance(ref, Mapping):
            evidence = (RuleEvidence(step=step, ref=dict(ref)),)
        return RuleMatch(dict(subject), values, evidence), key

    def _fingerprint(
        self,
        rule: str,
        inputs: Mapping[str, Any],
        subjects: list[dict[str, Any]] | None,
        implementation: Mapping[str, Any],
    ) -> str:
        canonical = _canonical_json(
            {
                "snapshot": self.snapshot_hash,
                "rule": rule,
                "inputs": inputs,
                "subjects": subjects,
                "implementation": implementation,
            }
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _encode_cursor(fingerprint: str, offset: int) -> str:
        raw = _canonical_json(
            {"version": 1, "fingerprint": fingerprint, "offset": offset}
        ).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

    @staticmethod
    def _decode_cursor(cursor: str | None, fingerprint: str) -> int:
        if cursor is None:
            return 0
        if not isinstance(cursor, str) or not cursor:
            raise OdaError("rule_scope_invalid", "Rule cursor is malformed")
        try:
            padded = cursor + "=" * (-len(cursor) % 4)
            raw = base64.b64decode(padded, altchars=b"-_", validate=True)
            payload = json.loads(raw)
        except (binascii.Error, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OdaError("rule_scope_invalid", "Rule cursor is malformed") from exc
        if (
            not isinstance(payload, dict)
            or set(payload) != {"version", "fingerprint", "offset"}
            or payload.get("version") != 1
            or payload.get("fingerprint") != fingerprint
            or isinstance(payload.get("offset"), bool)
            or not isinstance(payload.get("offset"), int)
            or payload["offset"] < 0
        ):
            raise OdaError(
                "rule_scope_invalid",
                "Rule cursor is invalid for this evaluation",
            )
        return payload["offset"]

    @staticmethod
    def _match_payload(match: RuleMatch, include_evidence: bool) -> dict[str, Any]:
        payload = {
            "subject": _json_value(match.subject),
            "values": _json_value(match.values),
        }
        if include_evidence:
            payload["evidence"] = [
                {"step": item.step, "ref": _json_value(item.ref)}
                for item in match.evidence
            ]
        return payload


def deepcopy_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    """Copy a JSON-shaped Query mapping without changing scalar types."""
    return {key: _deepcopy_value(item) for key, item in value.items()}


def _deepcopy_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _deepcopy_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_deepcopy_value(item) for item in value]
    return value


def _subject_key_from_values(
    key_parts: tuple[str, ...], values: Mapping[str, Any]
) -> SubjectKey:
    try:
        key = tuple((part, values[part]) for part in key_parts)
        hash(key)
    except (KeyError, TypeError) as exc:
        raise OdaError(
            "rule_evaluation_incomplete",
            "Rule result subject keys must be present scalar values",
        ) from exc
    return key


def _subject_sort_key(key: SubjectKey) -> tuple[str, ...]:
    return tuple(_canonical_json(value) for _, value in key)


def _resolve_result_path(row: Mapping[str, Any], path: str) -> Any:
    if path in row:
        return row[path]
    value: Any = row
    for segment in path.split("."):
        if not isinstance(value, Mapping):
            raise KeyError(path)
        value = value[segment]
    return value


def _match_sort_key(match: RuleMatch) -> str:
    return _canonical_json(
        {
            "values": match.values,
            "evidence": [
                {"step": evidence.step, "ref": evidence.ref}
                for evidence in match.evidence
            ],
        }
    )


def _node_type(node: QueryNode | DependencyRuleNode | SetNode) -> str:
    if isinstance(node, QueryNode):
        return "query"
    if isinstance(node, DependencyRuleNode):
        return "rule"
    return "set"


def _json_value(value: Any) -> Any:
    return to_jsonable_python(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(
        _json_value(value),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )


__all__ = [
    "DecisionState",
    "RuleEvaluator",
    "RuleBudget",
    "RuleEvidence",
    "RuleMatch",
    "RuleStepResult",
]
