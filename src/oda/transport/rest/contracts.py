"""Canonical agent-facing contracts for the Oda tool surface.

The REST, MCP and demo transports deliberately keep their own invocation
mechanics.  This module owns the metadata an agent needs to *choose* and
*call* a tool, so their schemas and reference documentation cannot drift.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Sequence, Type

from pydantic import BaseModel

from .app import (
    ColumnStatsRequest,
    ExpandRequest,
    InvokeActionRequest,
    ListConceptsRequest,
    PlanQueryRequest,
    PropertyLookupRequest,
    PropertyValuesRequest,
    QueryRequest,
    RecallRequest,
    RelateRequest,
    SampleRequest,
    VerifyRequest,
)


@dataclass(frozen=True)
class ToolContract:
    """Static, transport-independent description of an agent tool."""

    name: str
    summary: str
    when_to_use: str
    input_model: Optional[Type[BaseModel]]
    output_description: str
    error_codes: tuple[str, ...]
    rest_path: str
    mcp_exposed: bool = True
    demo_exposed: bool = True


def _tool(
    name: str,
    summary: str,
    when_to_use: str,
    input_model: Optional[Type[BaseModel]],
    output_description: str,
    *error_codes: str,
) -> ToolContract:
    return ToolContract(
        name=name,
        summary=summary,
        when_to_use=when_to_use,
        input_model=input_model,
        output_description=output_description,
        error_codes=error_codes or ("internal_error",),
        rest_path=f"/tools/{name}",
    )


TOOL_CONTRACTS: tuple[ToolContract, ...] = (
    _tool(
        "recall_ontology",
        "Discover relevant T-Box concepts using hybrid exact and semantic recall.",
        "Start when the task mentions unfamiliar business terms or you need to find the relevant object types.",
        RecallRequest,
        "Ranked concept cards with enough context to decide what to expand next.",
        "validation_error", "query_too_expensive", "db_error",
    ),
    _tool(
        "expand",
        "Return the complete definition of one object type.",
        "Use after recall, or before querying a known concept, to inspect its properties, links, actions, and bindings.",
        ExpandRequest,
        "The object's T-Box definition and data-shape metadata.",
        "validation_error", "unknown_concept", "db_error",
    ),
    _tool(
        "query_ontology",
        "Read A-Box instances with the validated structured query DSL; date ranges use operators such as invoice_date: {$gte: YYYY-MM-DD}.",
        "Use only after identifying the concept and fields; enable refs when the answer needs data attribution. In aggregate queries, use where for raw field filters and having only for aggregate aliases.",
        QueryRequest,
        "Rows, pagination information, optional digest, and optional attribution references.",
        "validation_error", "unknown_concept", "query_too_expensive", "schema_drift", "db_error",
    ),
    _tool(
        "invoke_action",
        "Run a permissioned action on an ontology instance.",
        "Use for an explicitly defined read or write action after expanding the target concept; dry-run before consequential writes.",
        InvokeActionRequest,
        "Action result, or an approval / idempotency outcome for protected operations.",
        "validation_error", "unknown_concept", "action_needs_approval", "not_found", "permission_denied", "db_error",
    ),
    _tool(
        "ontology_domains",
        "List the opt-in ontology domain index.",
        "Use to orient a task across multiple domains before recalling concepts within one of them.",
        None,
        "Domain names and descriptions available to the current tenant.",
        "db_error",
    ),
    _tool(
        "relate",
        "Find ontology link paths between two object types.",
        "Use when a task spans two concepts and you need the valid semantic join path.",
        RelateRequest,
        "Relationship paths and their metadata between the requested concepts.",
        "validation_error", "unknown_concept", "db_error",
    ),
    _tool(
        "property_values",
        "Inspect distinct scalar values and their counts.",
        "Use before filtering or grouping by categorical values; never assume an enum's actual data values.",
        PropertyValuesRequest,
        "Requested property values with counts, or values for available scalar properties.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "sample",
        "Return a small set of real instances for one object type.",
        "Use to inspect actual data shape and example values before formulating a precise query.",
        SampleRequest,
        "Representative instance rows for the requested concept.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "plan_query",
        "Compile an analytical intent into validated candidate query DSLs.",
        "Prefer for analytical or multi-concept questions instead of hand-writing a query; review candidates before execution. Hints support concepts, path, group_by, aggregate, filter, top_n, order_by, limit, and workflow; hints.path must be a list of concept names, while dotted strings are property paths. Use expand, column_stats, or sample for field details.",
        PlanQueryRequest,
        "Candidate DSL queries, grounding context, and notes about unresolved ambiguity.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "verify",
        "Re-run a query and check asserted claims against its result.",
        "Use immediately before reporting key quantities or factual claims derived from A-Box data.",
        VerifyRequest,
        "Claim-by-claim verification against a freshly executed query result.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "property_lookup",
        "Find object types that declare a named property.",
        "Use when you know a business field but not the concept that owns it.",
        PropertyLookupRequest,
        "Matching object types and property metadata.",
        "validation_error", "db_error",
    ),
    _tool(
        "list_concepts",
        "List object types, optionally constrained to one domain.",
        "Use to browse a known domain when semantic recall is not the right starting point.",
        ListConceptsRequest,
        "Concept names and concise descriptions.",
        "validation_error", "db_error",
    ),
    _tool(
        "column_stats",
        "Compute data-shape statistics for a concept property.",
        "Use before filtering, grouping, or interpreting a numeric/date field to check coverage and range.",
        ColumnStatsRequest,
        "Row, null, distinct, and applicable range or aggregate statistics.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
)


def validate_contracts(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> None:
    """Reject malformed registry entries before generating public artifacts."""
    names: set[str] = set()
    for contract in contracts:
        if not contract.name or contract.name in names:
            raise ValueError(f"tool contracts must have unique non-empty names: {contract.name!r}")
        names.add(contract.name)
        if contract.rest_path != f"/tools/{contract.name}":
            raise ValueError(f"invalid REST path for {contract.name!r}: {contract.rest_path!r}")
        if not all((contract.summary, contract.when_to_use, contract.output_description)):
            raise ValueError(f"incomplete agent metadata for {contract.name!r}")
        if not contract.error_codes:
            raise ValueError(f"missing documented errors for {contract.name!r}")


def contract_input_schema(contract: ToolContract) -> dict:
    """Return the OpenAI/MCP-compatible JSON Schema for a tool's inputs."""
    if contract.input_model is None:
        return {"type": "object", "properties": {}, "required": []}
    return contract.input_model.model_json_schema()


def contract_by_name(name: str) -> ToolContract:
    """Return a contract by its stable tool name."""
    for contract in TOOL_CONTRACTS:
        if contract.name == name:
            return contract
    raise KeyError(name)


def _contract_payload(contract: ToolContract) -> dict[str, Any]:
    """Return the stable machine-readable representation of one contract."""
    return {
        "name": contract.name,
        "summary": contract.summary,
        "when_to_use": contract.when_to_use,
        "input_schema": contract_input_schema(contract),
        "output_description": contract.output_description,
        "error_codes": list(contract.error_codes),
        "transports": {
            "rest": {"path": contract.rest_path},
            "mcp": contract.mcp_exposed,
            "demo": contract.demo_exposed,
        },
    }


def render_tool_contracts_json(
    contracts: Sequence[ToolContract] = TOOL_CONTRACTS,
) -> str:
    """Render the versioned, deterministic machine-readable contract."""
    validate_contracts(contracts)
    return json.dumps(
        {"version": 1, "tools": [_contract_payload(contract) for contract in contracts]},
        ensure_ascii=False,
        indent=2,
    ) + "\n"


def _schema_type(schema: dict[str, Any]) -> str:
    if "type" in schema:
        return str(schema["type"])
    variants = schema.get("anyOf")
    if isinstance(variants, list):
        names = [str(item["type"]) for item in variants if isinstance(item, dict) and "type" in item]
        return " | ".join(names) or "value"
    if "$ref" in schema:
        return str(schema["$ref"]).rsplit("/", 1)[-1]
    return "value"


def render_tools_markdown(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> str:
    """Render a concise, readable reference without environment-specific data."""
    validate_contracts(contracts)
    lines = [
        "# ODA agent tool reference",
        "",
        "This file is generated by `oda docs sync`; do not edit it manually.",
        "",
        "The tools provide T-Box business semantics and A-Box evidence to an agent. "
        "All tool calls return the standard ODA result envelope.",
    ]
    for contract in contracts:
        schema = contract_input_schema(contract)
        properties = schema.get("properties", {})
        required = set(schema.get("required", []))
        transports = [f"REST `{contract.rest_path}`"]
        if contract.mcp_exposed:
            transports.append("MCP")
        if contract.demo_exposed:
            transports.append("Demo Agent")
        lines.extend(
            [
                "",
                f"## `{contract.name}`",
                "",
                contract.summary,
                "",
                f"**When to use:** {contract.when_to_use}",
                "",
                f"**Available through:** {', '.join(transports)}.",
                "",
                "**Inputs**",
                "",
            ]
        )
        if properties:
            lines.extend(["| Field | Type | Required | Description |", "| --- | --- | --- | --- |"])
            for name, value in properties.items():
                field_schema = value if isinstance(value, dict) else {}
                description = str(field_schema.get("description", ""))
                lines.append(
                    f"| `{name}` | `{_schema_type(field_schema)}` | "
                    f"{'yes' if name in required else 'no'} | {description} |"
                )
        else:
            lines.append("This tool accepts no inputs.")
        lines.extend(
            [
                "",
                f"**Successful result:** {contract.output_description}",
                "",
                f"**Handle errors:** {', '.join(f'`{code}`' for code in contract.error_codes)}.",
            ]
        )
    return "\n".join(lines) + "\n"


def demo_tool_specs(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> list[dict]:
    """Build OpenAI-compatible function specs for the reference Demo Agent."""
    return [
        {
            "type": "function",
            "function": {
                "name": contract.name,
                "description": f"{contract.summary} When to use: {contract.when_to_use}",
                "parameters": contract_input_schema(contract),
            },
        }
        for contract in contracts
        if contract.demo_exposed
    ]


def artifact_contents() -> dict[Path, str]:
    """Return all tracked generated files relative to a repository root."""
    return {
        Path("docs/TOOLS.md"): render_tools_markdown(),
        Path("docs/generated/tool-contracts.json"): render_tool_contracts_json(),
    }


def sync_artifacts(root: Path = Path.cwd()) -> list[Path]:
    """Write generated contract artifacts and return their absolute paths."""
    written: list[Path] = []
    for relative_path, content in artifact_contents().items():
        path = root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written


def check_artifacts(root: Path = Path.cwd()) -> list[Path]:
    """Return generated artifact paths that are missing or differ from source."""
    return [
        relative_path
        for relative_path, content in artifact_contents().items()
        if not (root / relative_path).is_file()
        or (root / relative_path).read_text(encoding="utf-8") != content
    ]
