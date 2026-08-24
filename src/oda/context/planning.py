"""Grounded analytical-query planning and dependent workflow compilation."""

from __future__ import annotations

import re
from typing import Any, Callable, Optional

from ..abox.query.dsl import AggregateSpec, Query, group_by_key
from ..abox.query.rewrite import resolve_path
from ..tbox.model import TBox
from .plan import PlanHints


_NUMERIC_TYPES = {"int", "float", "decimal"}
_TOP_WORDS = {
    "best",
    "biggest",
    "highest",
    "largest",
    "most",
    "rank",
    "ranking",
    "top",
}
_COUNT_WORDS = {"count", "counts", "how", "many", "number"}
_ANTI_WORDS = {"empty", "missing", "never", "no", "none", "without", "zero"}
_SOLD_WORDS = {"bought", "buy", "purchase", "purchased", "sales", "sell", "sold", "unit", "units"}
_REVENUE_WORDS = {"amount", "revenue", "sales", "spend", "spent", "total"}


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

        template = self._template_from_intent(intent, select, parsed)
        if template is not None:
            candidates: list[dict] = []
            self._append_candidate(candidates, template)
            if candidates:
                confidence = 0.75
                rationale = f"template intent; concepts={concepts}; path={path}"
                self._emit("plan_query", intent=intent, candidates=len(candidates))
                for candidate in candidates:
                    candidate["confidence"] = confidence
                    candidate["rationale"] = rationale
                return {"candidates": candidates}

        aliases = {aggregate.effective_alias for aggregate in parsed.aggregate}
        group_keys = {group_by_key(item) for item in parsed.group_by}
        paths_to_check = [
            item for item in parsed.group_by if isinstance(item, str)
        ] + [
            item.date_bucket.property for item in parsed.group_by if not isinstance(item, str)
        ] + [
            aggregate.property_ for aggregate in parsed.aggregate if aggregate.property_ is not None
        ] + list(parsed.filter.keys())
        if parsed.top_n is not None:
            paths_to_check += parsed.top_n.partition_by
        invalid = [path_ref for path_ref in paths_to_check if not self._resolves(select, path_ref)]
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

    def _template_from_intent(self, intent: str, select: str, parsed: PlanHints) -> Optional[dict]:
        if parsed.group_by or parsed.aggregate or parsed.filter or parsed.order_by or parsed.top_n:
            return None
        intent_tokens = _tokens(intent)
        if intent_tokens & _ANTI_WORDS:
            candidate = self._anti_join_template(intent_tokens, select, parsed.limit)
            if candidate is not None:
                return candidate
        if intent_tokens & _TOP_WORDS:
            candidate = self._top_n_aggregate_template(intent_tokens, select, parsed.limit)
            if candidate is not None:
                return candidate
        if intent_tokens & _COUNT_WORDS and ({"by", "each", "per", "different"} & intent_tokens):
            candidate = self._count_by_dimension_template(intent_tokens, select, parsed.limit)
            if candidate is not None:
                return candidate
        return None

    def _top_n_aggregate_template(
        self, intent_tokens: set[str], select: str, limit: int
    ) -> Optional[dict]:
        measure = self._best_measure_path(intent_tokens, select)
        dimension = self._best_dimension_path(intent_tokens, select)
        if measure is None or dimension is None:
            return None
        alias = self._measure_alias(measure["path"], intent_tokens)
        return {
            "select": select,
            "group_by": [dimension["path"]],
            "aggregate": [
                {"function": "sum", "property": measure["path"], "alias": alias}
            ],
            "order_by": [{"property": alias, "direction": "desc"}],
            "limit": min(limit, 20),
        }

    def _count_by_dimension_template(
        self, intent_tokens: set[str], select: str, limit: int
    ) -> Optional[dict]:
        dimension = self._best_dimension_path(intent_tokens, select)
        if dimension is None:
            return None
        return {
            "select": select,
            "group_by": [dimension["path"]],
            "aggregate": [{"function": "count", "alias": "count"}],
            "order_by": [{"property": "count", "direction": "desc"}],
            "limit": min(limit, 100),
        }

    def _anti_join_template(self, intent_tokens: set[str], select: str, limit: int) -> Optional[dict]:
        link_path = self._best_relationship_path(intent_tokens, select)
        if link_path is None:
            return None
        dsl: dict[str, Any] = {
            "select": select,
            "where": {link_path: {"$empty": True}},
            "limit": min(limit, 100),
        }
        if intent_tokens & _COUNT_WORDS:
            dsl["aggregate"] = [{"function": "count", "alias": "count"}]
        return dsl

    def _best_measure_path(self, intent_tokens: set[str], select: str) -> Optional[dict]:
        candidates = [
            item for item in self._reachable_properties(select)
            if item["type"] in _NUMERIC_TYPES
        ]
        if not candidates:
            return None

        def score(item: dict) -> tuple[int, int]:
            tokens = item["tokens"]
            value = len(tokens & intent_tokens)
            if intent_tokens & _SOLD_WORDS and "quantity" in tokens:
                value += 8
            if intent_tokens & _REVENUE_WORDS and tokens & {"amount", "revenue", "spend", "total"}:
                value += 8
            if item["path"].count(".") == 0:
                value += 1
            return value, -item["path"].count(".")

        best = max(candidates, key=score)
        return best if score(best)[0] > 0 else None

    def _best_dimension_path(self, intent_tokens: set[str], select: str) -> Optional[dict]:
        candidates = [
            item for item in self._reachable_properties(select)
            if item["type"] in {"string", "enum", "date", "datetime"}
        ]
        if not candidates:
            return None
        display_names = {"city", "country", "full_name", "name", "state", "title"}

        def score(item: dict) -> tuple[int, int, int]:
            tokens = item["tokens"]
            value = len(tokens & intent_tokens) * 4
            if item["leaf"] in display_names:
                value += 2
            if tokens & {"id", "address", "email", "fax", "phone", "postal"}:
                value -= 3
            return value - (item["path"].count(".") * 3), -item["path"].count("."), len(item["path"])

        best = max(candidates, key=score)
        return best if score(best)[0] > 0 else None

    def _best_relationship_path(self, intent_tokens: set[str], select: str) -> Optional[str]:
        candidates = self._reachable_relationships(select)
        if not candidates:
            return None

        def score(item: dict) -> tuple[int, int]:
            tokens = item["tokens"]
            value = len(tokens & intent_tokens) * 4
            if intent_tokens & _SOLD_WORDS and tokens & {"invoice", "line", "lines", "purchase", "sale", "sell", "selling"}:
                value += 5
            if "direct" in intent_tokens and "direct" in tokens:
                value += 4
            return value - (item["path"].count(".") * 3), -item["path"].count(".")

        best = max(candidates, key=score)
        return best["path"] if score(best)[0] > 0 else None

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
                        "tokens": _tokens(" ".join([
                            *path_parts,
                            prop.description,
                            " ".join(prop.aliases),
                        ])),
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

    def _reachable_relationships(self, select: str, max_depth: int = 2) -> list[dict]:
        results: list[dict] = []

        def walk(
            concept: str,
            prefix: list[str],
            depth: int,
            seen: set[tuple[str, tuple[str, ...]]],
            concept_stack: set[str],
        ) -> None:
            ot = self._tbox.object_types[concept]
            for link_name, link in ot.links.items():
                path_parts = [*prefix, link_name]
                target_tokens = _tokens(link.target)
                results.append(
                    {
                        "path": ".".join(path_parts),
                        "tokens": _tokens(" ".join([
                            *path_parts,
                            link.target,
                            link.description,
                            " ".join(link.aliases),
                        ])) | target_tokens,
                    }
                )
                key = (link.target, tuple(path_parts))
                if depth < max_depth and key not in seen and link.target in self._tbox.object_types:
                    if link.target in concept_stack:
                        continue
                    walk(link.target, path_parts, depth + 1, seen | {key}, concept_stack | {link.target})

        walk(select, [], 0, set(), {select})
        return results

    def _measure_alias(self, path: str, intent_tokens: set[str]) -> str:
        leaf = path.rsplit(".", 1)[-1]
        if leaf == "quantity" and intent_tokens & _SOLD_WORDS:
            return "sold"
        if leaf in {"amount", "total"} and intent_tokens & _REVENUE_WORDS:
            return "revenue"
        return f"sum_{path.replace('.', '_')}"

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
