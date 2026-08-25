"""Shared domain error carrying a SPEC §8 machine-readable code."""

from __future__ import annotations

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
            "Use recall_ontology or list_concepts with kind 'rule', then expand the "
            "Rule to confirm its exact name and whether it has an implementation."
        )
    if code in {"rule_input_missing", "rule_input_invalid"}:
        return "Expand the Rule and retry with only its declared, type-correct inputs."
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
            f"Use recall_ontology, list_concepts, or property_lookup to find the "
            f"exact T-Box concept/property name, then retry {tool} with that name."
        )
    if code != "validation_error":
        return None

    if tool == "plan_query" and "Extra inputs are not permitted" in message:
        return (
            "plan_query hints support only concepts, path, group_by, aggregate, "
            "filter, compare, where_compare, top_n, order_by, limit, and workflow. For field details, "
            "use expand, column_stats, or sample instead of inventing hint fields."
        )
    if tool == "plan_query" and "path:" in message and "valid list" in message:
        return (
            "hints.path must be a list of concept names, for example "
            "[\"Customer\", \"Invoice\", \"InvoiceLine\", \"Track\", \"Genre\"]. "
            "Do not pass a string such as 'Customer -> Invoice'; dotted strings "
            "are property paths for group_by, filter, aggregate.property, or order_by."
        )
    if tool == "plan_query" and "workflow" in message and "bindings" in message:
        return (
            "Workflow bindings must be objects with from_step, from_path, and "
            "to_filter, plus optional mode \"scalar\" or \"in\". For example {\"from_step\":\"winner\", "
            "\"from_path\":\"track.album.title\", "
            "\"to_filter\":\"track.album.title\"}. Do not pass bindings as strings."
        )
    if tool == "query_ontology" and "having key" in message and "aggregate alias" in message:
        return (
            "In aggregate queries, having keys must be aggregate aliases. "
            "Use where for raw field filters, or give the aggregate an alias "
            "and reference that alias from having."
        )
    if "must be an integer" in message or "integer" in message.lower():
        if tool == "recall_ontology":
            return (
                "Retry recall_ontology with query as a non-empty string; top_k "
                "and token_budget as integers; threshold as a number between 0 and 1. "
                "Omit optional fields when unsure."
            )
        if tool in {"sample", "property_values"}:
            return (
                f"Retry {tool} with limit as an integer, or omit limit to use "
                "the server default."
            )

    tool_hints = {
        "recall_ontology": (
            "Retry recall_ontology with query as a non-empty string; top_k and "
            "token_budget as integers; threshold as a number between 0 and 1. "
            "Omit optional fields when unsure."
        ),
        "expand": (
            "Retry expand with an exact concept name from recall_ontology or list_concepts."
        ),
        "query_ontology": (
            "Retry query_ontology with one query object using known T-Box concept "
            "and property names. Put raw filters in where, aggregate filters in "
            "having by alias, and include_refs as a top-level tool argument."
        ),
        "invoke_action": (
            "Retry invoke_action with concept, action, key, and args matching the "
            "action definition returned by expand."
        ),
        "relate": (
            "Retry relate with exact concept names from recall_ontology or "
            "list_concepts, and provide kind_a/kind_b when a name is ambiguous."
        ),
        "property_values": (
            "Retry property_values with an exact concept and scalar property path; "
            "use expand or property_lookup if the field owner is unclear."
        ),
        "sample": (
            "Retry sample with an exact concept name and optional integer limit."
        ),
        "plan_query": (
            "Retry plan_query with intent plus optional hints using only concepts, "
            "path, group_by, aggregate, filter, compare, where_compare, top_n, "
            "order_by, limit, and workflow."
        ),
        "property_lookup": (
            "Retry property_lookup with the property name as a string."
        ),
        "list_concepts": (
            "Retry list_concepts with domain omitted or set to a known domain string."
        ),
        "column_stats": (
            "Retry column_stats with an exact concept and optional scalar property path."
        ),
    }
    return tool_hints.get(tool, f"Retry {tool} with arguments matching its tool schema.")
