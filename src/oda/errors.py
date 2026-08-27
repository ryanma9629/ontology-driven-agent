"""Shared domain error carrying a SPEC §8 machine-readable code."""

from __future__ import annotations

import re
from typing import Optional


class OdaError(Exception):
    """Base error for the ontology service.

    ``code`` is a machine-readable SPEC §8 error code; ``hint`` optionally
    tells the agent how to fix or route around the problem; ``details``
    carries structured extras (e.g. an approval id).
    """

    def __init__(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details


def repair_hint(tool: str, code: str, message: str) -> Optional[str]:
    """Return an agent-facing next-step hint for common tool errors."""
    if code in {"unknown_rule", "rule_not_executable"}:
        return (
            "Use find_ontology_entities or list_ontology_entities with kind 'rule', then call "
            "get_ontology_entity to confirm the Rule's exact name and whether it has an implementation."
        )
    if code in {"rule_input_missing", "rule_input_invalid"}:
        return "Call get_ontology_entity for the Rule, then retry with only its declared, type-correct inputs."
    if code == "rule_scope_invalid":
        return (
            "Retry with complete subject key objects from the Rule's subject Object Type, "
            "or omit subjects for unscoped positive matches."
        )
    if code in {
        "rule_dependency_cycle",
        "rule_backend_unsupported",
        "rule_evaluation_incomplete",
    }:
        return "The Rule could not be evaluated completely; inspect its expansion and service readiness."
    if code == "unknown_concept":
        return (
            f"Use find_ontology_entities, list_ontology_entities, or find_properties to find the "
            f"exact T-Box concept/property name, then retry {tool} with that name."
        )
    if code != "validation_error":
        return None

    if tool == "plan_abox_query" and "Extra inputs are not permitted" in message:
        return (
            "plan_abox_query hints support only concepts, path, group_by, aggregate, "
            "where, having, compare, where_compare, top_n, order_by, limit, and workflow. "
            "having keys must be aggregate aliases. For field details, "
            "use get_ontology_entity or inspect_abox instead of inventing hint fields."
        )
    if tool == "plan_abox_query" and "path:" in message and "valid list" in message:
        return (
            "hints.path must be a list of concept names, for example "
            "[\"Customer\", \"Invoice\", \"InvoiceLine\", \"Track\", \"Genre\"]. "
            "Do not pass a string such as 'Customer -> Invoice'; dotted strings "
            "are property paths for group_by, where, aggregate.property, or order_by."
        )
    if tool == "plan_abox_query" and "workflow" in message and "bindings" in message:
        return (
            "Workflow bindings must be objects with from_step, from_path, and "
            "to_filter, plus optional mode \"scalar\", \"in\", or \"not_in\". For example {\"from_step\":\"winner\", "
            "\"from_path\":\"track.album.title\", "
            "\"to_filter\":\"track.album.title\"}. Do not pass bindings as strings."
        )
    if tool == "query_abox" and "having key" in message and "aggregate alias" in message:
        return (
            "In aggregate queries, having keys must be aggregate aliases. "
            "Use where for raw field filters, or give the aggregate an alias "
            "and reference that alias from having."
        )
    project_path = re.search(r"project entry '([^']+)'", message)
    if tool == "query_abox" and project_path and "." in project_path.group(1):
        dotted_path = project_path.group(1)
        parts = dotted_path.split(".")
        if len(parts) > 2:
            return (
                "project only supports direct properties, and one-level traverse supports one link only. "
                f"The multi-hop path {dotted_path!r} cannot be returned as a row projection. "
                "Use a direct property, select an intermediate object type, or use a dotted path "
                "in where/group_by/aggregate when an analytical result is sufficient."
            )
        link, property_name = parts
        return (
            "project only supports direct properties of the selected object type. "
            f"To return {dotted_path!r}, remove it from project and use "
            f'traverse: [{{"link":"{link}","project":["{property_name}"]}}]. '
            "Use dotted property paths in where/group_by/aggregate instead."
        )
    if "must be an integer" in message or "integer" in message.lower():
        if tool == "find_ontology_entities":
            return (
                "Retry find_ontology_entities with query as a non-empty string; top_k "
                "and token_budget as integers; threshold as a number between 0 and 1. "
                "Omit optional fields when unsure."
            )
        if tool == "inspect_abox":
            return (
                "Retry inspect_abox with mode sample, stats, or values; concept as an exact object type; "
                "property when needed; and limit as an integer, or omit limit to use "
                "the server default."
            )

    tool_hints = {
        "find_ontology_entities": (
            "Retry find_ontology_entities with query as a non-empty string; top_k and "
            "token_budget as integers; threshold as a number between 0 and 1. "
            "Omit optional fields when unsure."
        ),
        "get_ontology_entity": (
            "Retry get_ontology_entity with an exact concept name from find_ontology_entities or list_ontology_entities."
        ),
        "query_abox": (
            "Retry query_abox with one query object using known T-Box concept "
            "and property names. Put raw filters in where, aggregate filters in "
            "having by alias, and include_refs as a top-level tool argument."
        ),
        "invoke_action": (
            "Retry invoke_action with concept, action, key, and args matching the "
            "action definition returned by get_ontology_entity."
        ),
        "find_entity_paths": (
            "Retry find_entity_paths with exact concept names from find_ontology_entities or "
            "list_ontology_entities, and provide kind_a/kind_b when a name is ambiguous."
        ),
        "inspect_abox": (
            "Retry inspect_abox with mode sample, stats, or values; an exact concept name; "
            "and an optional scalar property path for stats/values."
        ),
        "plan_abox_query": (
            "Retry plan_abox_query with intent plus optional hints using only concepts, "
            "path, group_by, aggregate, where, having, compare, where_compare, top_n, "
            "order_by, limit, and workflow."
        ),
        "find_properties": (
            "Retry find_properties with the property name as a string."
        ),
        "list_ontology_entities": (
            "Retry list_ontology_entities with domain omitted or set to a known domain string."
        ),
    }
    return tool_hints.get(tool, f"Retry {tool} with arguments matching its tool schema.")
