"""Shared domain error carrying a SPEC §8 machine-readable code."""

from __future__ import annotations

from typing import Optional

from .query_diagnostics import repair_requirements


def error_payload(code: str, message: str, hint: str | None = None, details: dict | None = None) -> dict:
    """Build the same public diagnostic for REST, MCP and reference agents."""
    payload = {"code": code, "message": message}
    if hint:
        payload["hint"] = hint
    if details:
        payload["details"] = details
    requirements = repair_requirements(details)
    if requirements is not None:
        payload["repair"] = requirements
    return payload


_DRIFT_SQLSTATES = {"42P01", "42703"}
_TIMEOUT_SQLSTATES = {"57014"}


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


def classify_database_error(exc: object) -> OdaError:
    """Translate a driver exception into a safe, public database failure.

    The driver may retain physical SQL, source expressions, or connection
    details.  Only the SQLSTATE classification crosses the service boundary.
    """
    original = getattr(exc, "orig", None)
    state = None
    if original is not None:
        state = getattr(original, "sqlstate", None) or getattr(original, "pgcode", None)
    safe_state = str(state) if state is not None else None
    details = {
        "failure_stage": "physical_execution",
        "repair_class": "physical_execution_failed",
        **({"sqlstate": safe_state} if safe_state is not None else {}),
    }
    if str(state) in _DRIFT_SQLSTATES:
        return OdaError(
            "schema_drift",
            "the T-Box mapping no longer matches the database schema",
            hint="run `oda drift-check` to list the broken mappings",
            details={**details, "repair_class": "schema_mapping_required"},
        )
    if str(state) in _TIMEOUT_SQLSTATES:
        return OdaError(
            "timeout",
            "the statement exceeded its time limit",
            hint="narrow the query with more specific filters",
            details={**details, "repair_class": "narrow_query_required"},
        )
    return OdaError(
        "db_error",
        "database error; check the T-Box mapping or database state",
        hint="a schema_drift or bad mapping usually surfaces here",
        details=details,
    )


def repair_hint(tool: str, code: str, message: str) -> Optional[str]:
    """Return an agent-facing next-step hint for common tool errors."""
    if code == "unknown_rule":
        return (
            "Use find_ontology_entities or list_ontology_entities with kind 'rule', then call "
            "get_ontology_entity to confirm the Rule's exact name."
        )
    if code == "unknown_concept":
        return (
            f"Use find_ontology_entities, list_ontology_entities, or find_properties to find the "
            f"exact T-Box concept/property name, then retry {tool} with that name."
        )
    if code != "validation_error":
        return None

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
            "Retry query_abox with one read-only Modeled SQL statement using exact T-Box "
            "Model and Property names, explicit projection aliases, and a separate "
            "parameters object. Use get_ontology_entity to inspect available fields and Links."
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
        "find_properties": (
            "Retry find_properties with the property name as a string."
        ),
        "list_ontology_entities": (
            "Retry list_ontology_entities with domain omitted or set to a known domain string."
        ),
    }
    return tool_hints.get(tool, f"Retry {tool} with arguments matching its tool schema.")
