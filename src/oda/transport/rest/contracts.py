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

from ..results import QueryToolResult
from ...abox.actions.contracts import ActionToolResult

from .app import (
    ExpandRequest,
    InspectAboxRequest,
    InvokeActionRequest,
    ListConceptsRequest,
    ModeledSqlRecipeRequest,
    PropertyLookupRequest,
    QueryRequest,
    RecallRequest,
    RelateRequest,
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
    examples: tuple[dict[str, Any], ...] = ()


def _tool(
    name: str,
    summary: str,
    when_to_use: str,
    input_model: Optional[Type[BaseModel]],
    output_description: str,
    *error_codes: str,
    examples: tuple[dict[str, Any], ...] = (),
) -> ToolContract:
    return ToolContract(
        name=name,
        summary=summary,
        when_to_use=when_to_use,
        input_model=input_model,
        output_description=output_description,
        error_codes=error_codes or ("internal_error",),
        rest_path=f"/tools/{name}",
        examples=examples,
    )


_QUERY_ONTOLOGY_EXAMPLES: tuple[dict[str, Any], ...] = (
    {
        "title": "Portable row count",
        "input": {
            "sql": "SELECT COUNT(*) AS customer_count FROM Customer AS c",
            "parameters": {},
        },
        "notes": "COUNT(*) counts rows; SELECT * remains forbidden because every public projection needs an explicit alias.",
    },
    {
        "title": "Annual sales with portable temporal bucketing",
        "input": {
            "sql": (
                "SELECT EXTRACT(YEAR FROM i.invoice_date) AS year, SUM(i.total) AS sales "
                "FROM Invoice AS i GROUP BY EXTRACT(YEAR FROM i.invoice_date) "
                "ORDER BY year LIMIT 10"
            ),
            "parameters": {},
        },
        "notes": "Use EXTRACT(YEAR FROM timestamp), not database-specific date functions.",
    },
    {
        "title": "Filtered instance retrieval with a named parameter",
        "input": {
            "sql": (
                "SELECT i.invoice_id AS invoice_id, i.total AS total "
                "FROM Invoice AS i WHERE i.invoice_date >= :from_date "
                "ORDER BY i.invoice_id LIMIT 20"
            ),
            "parameters": {"from_date": "2026-01-01"},
            "digest": False,
            "include_refs": True,
        },
        "notes": "Use exact Model and Property names returned by get_ontology_entity; bind values separately from SQL text.",
    },
    {
        "title": "Aggregate by an explicit projection alias",
        "input": {
            "sql": (
                "SELECT i.billing_country AS billing_country, SUM(i.total) AS revenue "
                "FROM Invoice AS i GROUP BY i.billing_country "
                "ORDER BY revenue DESC LIMIT 5"
            ),
            "parameters": {},
            "include_refs": True,
        },
        "notes": "Every output expression needs AS alias; aggregation remains ordinary read-only SQL.",
    },
    {
        "title": "CTE for a dependent analytical step",
        "input": {
            "sql": (
                "WITH totals AS (SELECT i.billing_country AS billing_country, SUM(i.total) AS revenue "
                "FROM Invoice AS i GROUP BY i.billing_country) "
                "SELECT totals.billing_country AS billing_country, totals.revenue AS revenue "
                "FROM totals AS totals ORDER BY totals.revenue DESC LIMIT 5"
            ),
            "parameters": {},
        },
        "notes": "Use non-recursive CTEs or subqueries when a later analytical step depends on an earlier result.",
    },
    {
        "title": "Comparison between two Derived Relations",
        "input": {
            "sql": (
                "WITH listed_prices AS (SELECT t.unit_price AS unit_price FROM Track AS t), "
                "charged_prices AS (SELECT line.unit_price AS unit_price FROM InvoiceLine AS line) "
                "SELECT listed_prices.unit_price AS unit_price FROM listed_prices AS listed_prices "
                "JOIN charged_prices AS charged_prices "
                "ON listed_prices.unit_price = charged_prices.unit_price LIMIT 20"
            ),
            "parameters": {},
        },
        "notes": "Only two typed CTE/subquery Derived Relations may use a direct compatible output-column equality; Model-to-Model joins still require a catalog Link.",
    },
)


TOOL_CONTRACTS: tuple[ToolContract, ...] = (
    _tool(
        "find_ontology_entities",
        "Discover relevant T-Box concepts using hybrid exact and semantic recall.",
        "Start when the task mentions unfamiliar business terms or you need to find the relevant object types.",
        RecallRequest,
        "Ranked concept cards with enough context to decide which entity to fetch next, and schema_ver identifying the inspected T-Box.",
        "validation_error", "query_too_expensive", "db_error",
    ),
    _tool(
        "get_ontology_entity",
        "Return the complete definition of one object type or Rule [experimental].",
        "Use after find_ontology_entities to inspect an object type's properties, links, actions, and bindings, or a Rule's name, purpose, definition, aliases, and domains [experimental]. A Rule is semantic context, not executable evidence.",
        ExpandRequest,
        "The requested object type or Rule [experimental] T-Box definition and schema_ver; includes public per-Property query and inspection capabilities and T-Box-derived Modeled SQL FROM/JOIN skeletons, never physical mappings. Pass this schema_ver as query_abox.expected_schema_ver to pin the inspected ontology.",
        "validation_error", "unknown_concept", "ambiguous_concept", "db_error",
    ),
    _tool(
        "get_modeled_sql_recipe",
        "Return one supported Modeled SQL authoring shape for a public root Model.",
        "Use after T-Box discovery when you know whether the question is a lookup, aggregate, ranking, EXISTS, or NOT EXISTS query and need a safe structural template. For a multi-Model aggregate or segmented analysis, first call find_entity_paths, then pass its ordered public Link names as link_path and an evidence_plan declaring root_grain, final_projection_aliases, filters, and scalar or bounded result_shape. segmented_aggregate returns a bounded aggregate stage plus an optional drill-down stage for at most three returned segments.",
        ModeledSqlRecipeRequest,
        "A public-property placeholder template, structural guidance, T-Box-derived query context, optional composed path context and fan-out CTE scaffold, plus required or conditional evidence requirements. segmented_aggregate also returns bounded ordered stages; it never executes SQL or returns physical mappings.",
        "validation_error", "unknown_concept", "db_error",
    ),
    _tool(
        "query_abox",
        "Read A-Box instances with validated read-only Modeled SQL grounded in the active T-Box.",
        "Use after identifying Models, public Properties, and their capabilities. Write one SELECT or UNION query with explicit projection aliases, Model aliases, named parameters, and LIMIT <= 100; join Models only as source.link = target_alias using a declared T-Box Link, with INNER JOIN or LEFT JOIN only. On errors, follow error.repair.next_step and max_equivalent_retries; the caller owns retry history. COUNT(*) is valid for row counts; use EXTRACT(YEAR FROM timestamp) for temporal buckets and CAST('2025-01-01' AS DATE) for typed temporal literals. A CTE-to-CTE Derived Relation comparison may use direct compatible output-column equality; it never creates a Link. Enable refs when the answer needs data attribution. Optional mode=validate compiles without database I/O and returns a short-lived preflight_id; execute with that ID alone to run the exact validated query. Raw SQL execution remains available. Pass expected_schema_ver to require the inspected T-Box version.",
        QueryRequest,
        "Execute: flat items, truncated, optional digest/refs, and metadata with schema_ver, typed columns, effective_limit, truncation_reasons, reference_level. Validate: mode, valid, validation_scope=static, schema_ver, typed columns, effective_limit, preflight_id; no rows or physical SQL.",
        "validation_error", "preflight_authorization_rejected", "unknown_concept", "query_too_expensive", "query_execution_error", "schema_drift", "schema_version_mismatch", "timeout", "db_error",
        examples=_QUERY_ONTOLOGY_EXAMPLES,
    ),
    _tool(
        "invoke_action",
        "Run a permissioned action on an ontology instance.",
        "Inspect the Action through get_ontology_entity first. Required mode: preview prepares without business writes; execute submits a new intent or continues an invocation_id; status reads an invocation_id without provider calls or state changes. New writes require a stable idempotency_key from their first preview/execute. Status and by-ID execute accept no business arguments. Approval happens outside Agent tools and never executes. Only status=succeeded means completion; pending_approval and ready do not. Never automatically retry unknown effects or change keys to bypass a pending operation.",
        InvokeActionRequest,
        "Durable invocation_id, mode, status, effect_state, versions, timestamps, approval, public preview, result availability, receipt/error, and next_step. Transport ok=true does not imply business completion.",
        "validation_error", "unknown_concept", "conflict", "not_found", "permission_denied", "action_configuration_error", "action_outcome_unknown", "schema_drift", "db_error",
    ),
    _tool(
        "find_entity_paths",
        "Find ontology paths between two object types or Rules [experimental].",
        "Use when a task spans two ontology concepts and you need the valid typed semantic path.",
        RelateRequest,
        "Relationship paths with per-hop metadata and T-Box-derived public Modeled SQL FROM/JOIN skeletons between the requested concepts.",
        "validation_error", "unknown_concept", "ambiguous_concept", "db_error",
    ),
    _tool(
        "inspect_abox",
        "Inspect A-Box data shape for one object type using sample rows, property statistics, or distinct values.",
        "Use mode=sample to inspect example rows, mode=stats before filtering/grouping numeric or date fields, and mode=values only when the Property capability returned by get_ontology_entity includes values; never guess enum values.",
        InspectAboxRequest,
        "Sample instance rows, property statistics, or distinct values depending on the requested mode.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "find_properties",
        "Find object types that declare a named property.",
        "Use when you know a business field but not the concept that owns it.",
        PropertyLookupRequest,
        "Matching object types and property metadata.",
        "validation_error", "db_error",
    ),
    _tool(
        "list_ontology_entities",
        "List ontology domains, object types, or Rules [experimental].",
        "Use include_domains=true to orient across domains, or domain/kind to browse known ontology content when semantic recall is not the right starting point.",
        ListConceptsRequest,
        "Optional domain names plus object type or Rule [experimental] names and concise descriptions.",
        "validation_error", "db_error",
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
        **({"output_schema": QueryToolResult.model_json_schema()} if contract.name == "query_abox" else {}),
        **({"output_schema": ActionToolResult.model_json_schema()} if contract.name == "invoke_action" else {}),
        "error_codes": list(contract.error_codes),
        "examples": list(contract.examples),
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


def _json_for_docs(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2)


def _compact_example_text(examples: tuple[dict[str, Any], ...]) -> str:
    """Render only callable argument objects for a function description.

    Contract examples contain documentation metadata (``title`` and ``notes``)
    around their actual ``input``. That wrapper must not look like function
    arguments to a tool-calling model.
    """
    if not examples:
        return ""
    parts = []
    for example in examples:
        title = example.get("title", "Example")
        sections: list[str] = []
        if "input" in example:
            sections.append(
                "Call arguments: "
                + json.dumps(example["input"], ensure_ascii=False, separators=(",", ":"))
            )
        for alternative in example.get("alternatives") or []:
            payload = alternative.get("input", alternative)
            sections.append(
                "Alternative call arguments: "
                + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            )
        if example.get("notes"):
            sections.append(f"Guidance: {example['notes']}")
        parts.append(f"{title}. " + " ".join(sections))
    return " Examples: " + " ".join(parts)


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
        if contract.examples:
            lines.extend(["", "**Examples**", ""])
            for example in contract.examples:
                title = str(example.get("title", "Example"))
                lines.extend([f"### {title}", ""])
                if example.get("notes"):
                    lines.extend([str(example["notes"]), ""])
                if "input" in example:
                    lines.extend(["```json", _json_for_docs(example["input"]), "```", ""])
                if example.get("alternatives"):
                    lines.extend(["Alternatives:", ""])
                    for alternative in example["alternatives"]:
                        lines.extend(["```json", _json_for_docs(alternative), "```", ""])
    return "\n".join(lines) + "\n"


def tool_description(contract: ToolContract | str) -> str:
    """Render one canonical description for MCP and OpenAI-compatible tools."""
    if isinstance(contract, str):
        contract = next(item for item in TOOL_CONTRACTS if item.name == contract)
    return (
        f"{contract.summary} When to use: {contract.when_to_use}"
        f"{_compact_example_text(contract.examples)}"
    )


def demo_tool_specs(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> list[dict]:
    """Build OpenAI-compatible function specs for the reference Demo Agent."""
    return [
        {
            "type": "function",
            "function": {
                "name": contract.name,
                "description": tool_description(contract),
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
