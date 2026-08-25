"""Grounded analytical-query planning and dependent workflow compilation."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from ..abox.query.dsl import AggregateSpec, Query, group_by_key
from ..abox.query.rewrite import resolve_path
from ..tbox.model import TBox
from .plan import PlanHints


def _tokens(text: str) -> set[str]:
    return {
        token
        for token in re.split(r"[^a-z0-9]+", text.lower().replace("_", " "))
        if token
    }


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

        if not self._has_query_shape(parsed):
            return {
                "cannot_plan": {
                    "code": "insufficient_hints",
                    "reason": (
                        "plan_query no longer infers analytical query shape from "
                        "natural-language keywords alone"
                    ),
                    "suggestion": (
                        "provide explicit hints such as group_by, aggregate, "
                        "filter, order_by, top_n, or workflow"
                    ),
                }
            }

        aliases = {aggregate.effective_alias for aggregate in parsed.aggregate}
        group_keys = {group_by_key(item) for item in parsed.group_by}
        property_paths_to_check = [
            item for item in parsed.group_by if isinstance(item, str)
        ] + [
            item.date_bucket.property for item in parsed.group_by if not isinstance(item, str)
        ] + [
            aggregate.property_ for aggregate in parsed.aggregate if aggregate.property_ is not None
        ]
        if parsed.top_n is not None:
            property_paths_to_check += parsed.top_n.partition_by
        invalid = [
            path_ref for path_ref in property_paths_to_check
            if not self._resolves(select, path_ref)
        ]
        for path_ref, cond in parsed.filter.items():
            if not self._filter_resolves(select, path_ref, cond):
                invalid.append(path_ref)
        for order in parsed.order_by:
            if (
                order.property not in aliases
                and order.property not in group_keys
                and not self._resolves(select, order.property)
            ):
                invalid.append(order.property)
        if parsed.top_n is not None:
            for order in parsed.top_n.order_by:
                if (
                    order.property not in aliases
                    and order.property not in group_keys
                    and not self._resolves(select, order.property)
                ):
                    invalid.append(order.property)
        if invalid:
            return self._unresolved_path_result(select, sorted(set(invalid)))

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
            output_paths = {
                _dsl_group_key(item) for item in dsl.get("group_by") or []
            } | {
                item.get("alias")
                or f"{item['function']}_{item.get('property', '').replace('.', '_')}"
                for item in dsl.get("aggregate") or []
            }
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

    def _filter_resolves(self, concept: str, path: str, cond: Any) -> bool:
        if self._is_relationship_filter(cond):
            return self._relationship_resolves(concept, path)
        return self._resolves(concept, path)

    @staticmethod
    def _is_relationship_filter(cond: Any) -> bool:
        return (
            isinstance(cond, dict)
            and len(cond) == 1
            and bool({"$exists", "$empty"} & set(cond))
        )

    def _relationship_resolves(self, concept: str, path: str) -> bool:
        current = self._tbox.object_types.get(concept)
        if current is None:
            return False
        parts = path.split(".")
        for part in parts[:-1]:
            link = current.links.get(part)
            if link is None:
                return False
            current = self._tbox.object_types.get(link.target)
            if current is None:
                return False
        return parts[-1] in current.links

    @staticmethod
    def _has_query_shape(parsed: PlanHints) -> bool:
        return bool(
            parsed.group_by
            or parsed.aggregate
            or parsed.filter
            or parsed.top_n
            or parsed.order_by
        )

    def _unresolved_path_result(self, select: str, invalid: list[str]) -> dict:
        for path_ref in invalid:
            candidates = self._path_candidates(select, path_ref)
            if candidates:
                code = "ambiguous_path" if len(candidates) > 1 else "unresolved_path"
                return {
                    "cannot_plan": {
                        "code": code,
                        "reason": (
                            f"{path_ref!r} is not a direct resolvable path from "
                            f"{select!r}; choose an explicit dotted path"
                        ),
                        "field": path_ref,
                        "concept": select,
                        "candidates": candidates,
                        "suggestion": (
                            "choose one candidate path and call plan_query again "
                            "with the full dotted path"
                        ),
                    }
                }
        return {
            "cannot_plan": {
                "code": "unknown_path",
                "reason": f"unresolvable property path(s): {invalid}",
                "suggestion": (
                    "use expand, property_lookup, or relate to find valid "
                    "concept/property paths"
                ),
            }
        }

    def _path_candidates(self, select: str, path_ref: str, limit: int = 10) -> list[dict]:
        if not isinstance(path_ref, str) or "." in path_ref:
            return []
        wanted = _tokens(path_ref)
        if not wanted:
            return []
        candidates = [
            self._candidate_payload(item)
            for item in self._reachable_properties(select)
            if item["path"] != path_ref
            and (
                item["leaf"] == path_ref
                or wanted <= item["path_tokens"]
            )
        ]
        candidates.sort(
            key=lambda item: (
                item["distance"],
                0 if item["target_property"] == path_ref else 1,
                item["path"].count("."),
                item["path"],
            )
        )
        return candidates[:limit]

    @staticmethod
    def _candidate_payload(item: dict) -> dict:
        return {
            "path": item["path"],
            "kind": "property",
            "target_concept": item["target_concept"],
            "target_property": item["target_property"],
            "type": item["type"],
            "via": item["via"],
            "description": item["description"],
            "distance": item["distance"],
        }

    def _reachable_properties(self, select: str, max_depth: int = 3) -> list[dict]:
        results: list[dict] = []

        def walk(
            concept: str,
            prefix: list[str],
            depth: int,
            seen: set[tuple[str, tuple[str, ...]]],
            concept_stack: set[str],
        ) -> None:
            ot = self._tbox.object_types[concept]
            for prop_name, prop in ot.properties.items():
                path_parts = [*prefix, prop_name]
                results.append(
                    {
                        "path": ".".join(path_parts),
                        "leaf": prop_name,
                        "type": prop.type,
                        "target_concept": concept,
                        "target_property": prop_name,
                        "via": list(prefix),
                        "description": prop.description,
                        "distance": len(prefix),
                        "path_tokens": _tokens(" ".join(path_parts)),
                    }
                )
            if depth >= max_depth:
                return
            for link_name, link in ot.links.items():
                key = (link.target, tuple([*prefix, link_name]))
                if key in seen or link.target not in self._tbox.object_types:
                    continue
                if link.target in concept_stack:
                    continue
                walk(link.target, [*prefix, link_name], depth + 1, seen | {key}, concept_stack | {link.target})

        walk(select, [], 0, set(), {select})
        return results

    def _append_candidate(self, candidates: list[dict], dsl: dict) -> None:
        try:
            candidate = _compact_query_dsl(
                Query.model_validate(dsl).model_dump(by_alias=True, exclude_none=True)
            )
        except Exception:
            return
        if not candidates or candidate != candidates[0]["dsl"]:
            candidates.append({"dsl": candidate, "rationale": "", "confidence": 0.0})


def _dsl_group_key(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict) and "date_bucket" in item:
        return item["date_bucket"]["alias"]
    return group_by_key(item)


def _compact_query_dsl(dsl: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, value in dsl.items():
        if value in ({}, []):
            continue
        if key == "aggregate":
            compact[key] = [
                {k: v for k, v in item.items() if not (k == "distinct" and v is False)}
                for item in value
            ]
            continue
        compact[key] = value
    return compact
