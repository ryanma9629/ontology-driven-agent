"""Grounded analytical-query planning and dependent workflow compilation."""

from __future__ import annotations

from typing import Any, Callable, Optional

from ..abox.query.dsl import AggregateSpec, Query
from ..abox.query.rewrite import resolve_path
from ..tbox.model import TBox
from .plan import PlanHints


class QueryPlanner:
    """Compile agent intent and validated hints into executable query DSL."""

    def __init__(
        self,
        tbox: TBox,
        recall: Callable[..., dict],
        relate: Callable[..., dict],
        emit: Callable[..., None],
    ) -> None:
        self._tbox = tbox
        self._recall = recall
        self._relate = relate
        self._emit = emit

    def plan(self, intent: str, hints: Optional[dict] = None) -> dict:
        parsed = PlanHints.model_validate(hints or {})
        if parsed.workflow:
            return self._compile_workflow(intent, parsed.workflow)

        concepts = list(parsed.concepts)
        if not concepts:
            concepts = [card["name"] for card in self._recall(intent, top_k=3)["cards"]]
        for concept in concepts:
            if concept not in self._tbox.object_types:
                return {"cannot_plan": {"reason": f"unknown concept {concept!r}", "suggestion": "call recall_ontology to find valid concept names"}}
        if not concepts:
            return {"cannot_plan": {"reason": "no concepts could be resolved from the intent", "suggestion": "provide hints.concepts or rephrase the intent"}}
        select = concepts[0]

        if parsed.path:
            for concept in parsed.path:
                if concept not in self._tbox.object_types:
                    return {"cannot_plan": {"reason": f"unknown concept {concept!r} in path", "suggestion": "call relate to find a valid path"}}
            path = list(parsed.path)
        elif len(concepts) >= 2:
            related = self._relate(concepts[0], concepts[-1])
            path = related["paths"][0]["concepts"] if related["paths"] else [select]
        else:
            path = [select]

        aliases = {aggregate.effective_alias for aggregate in parsed.aggregate}
        paths_to_check = list(parsed.group_by) + [
            aggregate.property_ for aggregate in parsed.aggregate if aggregate.property_ is not None
        ] + list(parsed.filter.keys())
        if parsed.top_n is not None:
            paths_to_check += parsed.top_n.partition_by
        invalid = [path_ref for path_ref in paths_to_check if not self._resolves(select, path_ref)]
        for order in parsed.order_by:
            if order.property not in aliases and not self._resolves(select, order.property):
                invalid.append(order.property)
        if parsed.top_n is not None:
            for order in parsed.top_n.order_by:
                if order.property not in aliases and not self._resolves(select, order.property):
                    invalid.append(order.property)
        if invalid:
            return {"cannot_plan": {"reason": f"unresolvable property path(s): {sorted(invalid)}", "suggestion": "use property_values or expand to find valid property paths"}}

        aggregates = parsed.aggregate or [AggregateSpec(function="count")]
        base: dict[str, Any] = {"select": select, "limit": min(parsed.limit, 100)}
        if parsed.group_by:
            base["group_by"] = list(parsed.group_by)
        if parsed.filter:
            base["where"] = dict(parsed.filter)
        if parsed.top_n is not None:
            base["top_n"] = parsed.top_n.model_dump(by_alias=True, exclude_none=True)
        base["aggregate"] = [aggregate.model_dump(by_alias=True, exclude_none=True) for aggregate in aggregates]

        candidates: list[dict] = []
        first = dict(base)
        if parsed.order_by:
            first["order_by"] = [order.model_dump() for order in parsed.order_by]
        self._append_candidate(candidates, first)
        if not parsed.order_by and (parsed.group_by or parsed.aggregate):
            second = dict(base)
            second["order_by"] = [{"property": aggregates[0].effective_alias, "direction": "desc"}]
            self._append_candidate(candidates, second)
        if not candidates:
            return {"cannot_plan": {"reason": "could not form a valid query from the given hints", "suggestion": "simplify the intent or provide fewer constraints"}}

        confidence = 0.9 if parsed.aggregate else 0.6
        if not parsed.path and len(concepts) >= 2:
            confidence = min(confidence, 0.7)
        rationale = f"concepts={concepts}; path={path}; measure={'+'.join(aggregate.effective_alias for aggregate in aggregates)}"
        self._emit("plan_query", intent=intent, candidates=len(candidates))
        for candidate in candidates:
            candidate["confidence"] = confidence
            candidate["rationale"] = rationale
        return {"candidates": candidates}

    def _compile_workflow(self, intent: str, steps: list[dict]) -> dict:
        ids = [step.get("id") for step in steps]
        if not ids or any(not isinstance(step_id, str) or not step_id for step_id in ids):
            return {"cannot_plan": {"reason": "workflow steps require unique non-empty ids"}}
        if len(set(ids)) != len(ids):
            return {"cannot_plan": {"reason": "workflow step ids must be unique"}}
        compiled: list[dict] = []
        known: set[str] = set()
        outputs: dict[str, set[str]] = {}
        reserved = {"id", "depends_on", "bindings", "intent"}
        for raw in steps:
            step_id = raw["id"]
            dependencies = list(raw.get("depends_on") or [])
            unknown = [dependency for dependency in dependencies if dependency not in known]
            if unknown:
                return {"cannot_plan": {"reason": f"workflow step {step_id!r} depends on unknown or later step(s): {unknown}"}}
            hints = {key: value for key, value in raw.items() if key not in reserved}
            result = self.plan(raw.get("intent") or intent, hints)
            if "cannot_plan" in result:
                return result
            dsl = result["candidates"][0]["dsl"]
            bindings = list(raw.get("bindings") or [])
            output_paths = set(dsl.get("group_by") or []) | {item.get("alias") or f"{item['function']}_{item.get('property', '').replace('.', '_')}" for item in dsl.get("aggregate") or []}
            for binding in bindings:
                source_step, source_path, target_filter = binding.get("from_step"), binding.get("from_path"), binding.get("to_filter")
                if source_step not in dependencies or source_path not in outputs.get(source_step, set()):
                    return {"cannot_plan": {"reason": f"invalid binding in {step_id!r}: source must be a selected path from a dependency"}}
                if not self._resolves(dsl["select"], target_filter):
                    return {"cannot_plan": {"reason": f"invalid binding target {target_filter!r} in {step_id!r}"}}
            compiled.append({"id": step_id, "dsl": dsl, "depends_on": dependencies, "bindings": bindings})
            known.add(step_id)
            outputs[step_id] = output_paths
        return {"workflow": {"steps": compiled}}

    def _resolves(self, concept: str, path: str) -> bool:
        try:
            resolve_path(self._tbox, concept, path)
        except Exception:
            return False
        return True

    def _append_candidate(self, candidates: list[dict], dsl: dict) -> None:
        try:
            candidate = Query.model_validate(dsl).model_dump(exclude_none=True)
        except Exception:
            return
        if not candidates or candidate != candidates[0]["dsl"]:
            candidates.append({"dsl": candidate, "rationale": "", "confidence": 0.0})


def verify_claims(
    query_fn: Callable[..., dict], query: dict, claims: list[dict], emit: Callable[..., None]
) -> dict:
    """Re-run a query and independently evaluate the supplied assertions."""
    from .verify import Claim, compare

    parsed_claims = [Claim.model_validate(claim) for claim in claims]
    items = query_fn(query, digest=False)["items"]
    results: list[dict] = []
    for claim in parsed_claims:
        target = _match_item(items, claim.where)
        if target is None:
            results.append(
                {
                    "path": claim.path,
                    "verdict": "unverifiable",
                    "claimed": claim.value,
                    "actual": None,
                    "reason": "no unambiguous matching row",
                }
            )
            continue
        if claim.path not in target:
            results.append(
                {
                    "path": claim.path,
                    "verdict": "unverifiable",
                    "claimed": claim.value,
                    "actual": None,
                    "reason": f"path {claim.path!r} not in result",
                }
            )
            continue
        actual = target[claim.path]
        verdict, diff = compare(actual, claim.op, claim.value, claim.tolerance)
        result = {
            "path": claim.path,
            "verdict": verdict,
            "claimed": claim.value,
            "actual": actual,
            "reason": f"{claim.op} {claim.value!r}",
        }
        if diff is not None:
            result["diff"] = diff
        results.append(result)
    all_true = all(result["verdict"] == "true" for result in results)
    emit("verify", claims=len(results), all_true=all_true)
    return {"claims": results, "all_true": all_true}


def _match_item(items: list[dict], where: Optional[dict]) -> Optional[dict]:
    if where is None:
        return items[0] if len(items) == 1 else None
    matches = [item for item in items if all(item.get(key) == value for key, value in where.items())]
    return matches[0] if len(matches) == 1 else None
