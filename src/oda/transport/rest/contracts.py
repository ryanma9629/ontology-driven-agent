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
    ExpandRequest,
    EvaluateRuleRequest,
    InspectAboxRequest,
    InvokeActionRequest,
    ListConceptsRequest,
    PlanQueryRequest,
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
        "title": "Monthly revenue trend with date_bucket",
        "input": {
            "query": {
                "select": "Invoice",
                "group_by": [
                    {
                        "date_bucket": {
                            "property": "invoice_date",
                            "grain": "month",
                            "alias": "invoice_month",
                        }
                    }
                ],
                "aggregate": [
                    {"function": "sum", "property": "total", "alias": "revenue"}
                ],
                "order_by": [{"property": "invoice_month", "direction": "asc"}],
            },
            "digest": False,
            "include_refs": True,
        },
        "notes": "Use date_bucket objects in group_by for day/month/quarter/year trends.",
    },
    {
        "title": "Aggregate groups filtered by having",
        "input": {
            "query": {
                "select": "Invoice",
                "group_by": ["customer.country"],
                "aggregate": [
                    {"function": "sum", "property": "total", "alias": "revenue"}
                ],
                "having": {"revenue": {"$gt": 200}},
                "order_by": [{"property": "revenue", "direction": "desc"}],
            },
            "include_refs": True,
        },
        "notes": "having keys must be aggregate aliases; raw field filters belong in where.",
    },
    {
        "title": "Relationship existence and emptiness",
        "input": {
            "query": {
                "select": "Track",
                "where": {"invoice_lines": {"$exists": True}},
                "aggregate": [{"function": "count", "alias": "tracks_with_sales"}],
            }
        },
        "alternatives": [
            {
                "query": {
                    "select": "Track",
                    "where": {"invoice_lines": {"$empty": True}},
                    "aggregate": [{"function": "count", "alias": "tracks_without_sales"}],
                }
            }
        ],
        "notes": "$exists/$empty apply to relationship links such as invoice_lines.",
    },
    {
        "title": "Median aggregate",
        "input": {
            "query": {
                "select": "Invoice",
                "aggregate": [
                    {"function": "median", "property": "total", "alias": "median_total"}
                ],
            }
        },
        "notes": "median requires a numeric property.",
    },
    {
        "title": "Top N items per group",
        "input": {
            "query": {
                "select": "InvoiceLine",
                "group_by": ["track.genre.name", "track.name"],
                "aggregate": [
                    {"function": "sum", "property": "quantity", "alias": "sold"}
                ],
                "top_n": {
                    "partition_by": ["track.genre.name"],
                    "order_by": [{"property": "sold", "direction": "desc"}],
                    "per_group": 5,
                },
                "order_by": [{"property": "track.genre.name", "direction": "asc"}],
            }
        },
        "notes": "top_n requires group_by + aggregate; partition_by must be a group key and order_by must use a group key or aggregate alias.",
    },
    {
        "title": "Metric change between two dates",
        "input": {
            "query": {
                "select": "CustomerBalanceSnapshot",
                "compare": {
                    "entity": "customer_id",
                    "time": "snapshot_date",
                    "metric": "aum_balance",
                    "mode": "between",
                    "from": "2025-07-31",
                    "to": "2026-06-30",
                    "start_alias": "aum_start",
                    "end_alias": "aum_end",
                    "delta_alias": "aum_delta",
                },
                "where_compare": {"aum_delta": {"$lt": 0}},
                "order_by": [{"property": "aum_delta", "direction": "asc"}],
            }
        },
        "notes": "compare is for cross-row metric changes; where_compare filters compare output aliases such as delta.",
    },
)


_PLAN_QUERY_EXAMPLES: tuple[dict[str, Any], ...] = (
    {
        "title": "Ask the planner for top-N-per-group DSL",
        "input": {
            "intent": "top five tracks by units sold within each genre",
            "hints": {
                "concepts": ["InvoiceLine"],
                "group_by": ["track.genre.name", "track.name"],
                "aggregate": [
                    {"function": "sum", "property": "quantity", "alias": "sold"}
                ],
                "top_n": {
                    "partition_by": ["track.genre.name"],
                    "order_by": [{"property": "sold", "direction": "desc"}],
                    "per_group": 5,
                },
            },
        },
        "notes": "Use plan_abox_query when you want Oda to validate explicit structured hints and compile the final query DSL before execution.",
    },
    {
        "title": "Ask the planner for dependent compare workflow",
        "input": {
            "intent": "identify customers with AUM decline, then analyze their transactions",
            "hints": {
                "workflow": [
                    {
                        "id": "decliners",
                        "concepts": ["CustomerBalanceSnapshot"],
                        "compare": {
                            "entity": "customer_id",
                            "time": "snapshot_date",
                            "metric": "aum_balance",
                            "mode": "previous_period",
                            "delta_alias": "aum_delta",
                        },
                        "where_compare": {"aum_delta": {"$lt": 0}},
                    },
                    {
                        "id": "transactions",
                        "concepts": ["BankTransaction"],
                        "depends_on": ["decliners"],
                        "bindings": [
                            {
                                "from_step": "decliners",
                                "from_path": "customer_id",
                                "to_filter": "customer_id",
                                "mode": "in",
                            }
                        ],
                        "group_by": ["transaction_type"],
                        "aggregate": [
                            {"function": "sum", "property": "amount", "alias": "amount"}
                        ],
                    },
                ]
            },
        },
        "notes": "Use workflow binding mode=in to keep a returned key set, or mode=not_in to exclude it in the next step.",
    },
)


TOOL_CONTRACTS: tuple[ToolContract, ...] = (
    _tool(
        "find_ontology_entities",
        "Discover relevant T-Box concepts using hybrid exact and semantic recall.",
        "Start when the task mentions unfamiliar business terms or you need to find the relevant object types.",
        RecallRequest,
        "Ranked concept cards with enough context to decide which entity to fetch next.",
        "validation_error", "query_too_expensive", "db_error",
    ),
    _tool(
        "get_ontology_entity",
        "Return the complete definition of one object type or Rule [experimental].",
        "Use after find_ontology_entities to inspect an object type's properties, links, actions, and bindings, or a Rule's definition and evaluation metadata [experimental].",
        ExpandRequest,
        "The requested object type or Rule [experimental] T-Box definition, including applicable metadata.",
        "validation_error", "unknown_concept", "ambiguous_concept", "db_error",
    ),
    _tool(
        "query_abox",
        "Read A-Box instances with the validated structured query DSL; filters support ranges such as invoice_date: {$gte: YYYY-MM-DD}, null checks, relationship exists/empty checks, date buckets in aggregate group_by, and compare for cross-row metric changes.",
        "Use only after identifying the concept and fields; enable refs when the answer needs data attribution. project only supports direct properties of the selected object type; return linked properties with one-level traverse (for example traverse: [{link: customer, project: [full_name]}]). In aggregate queries, use where for raw field filters, having only for aggregate aliases, and group_by date_bucket objects for day/month/quarter/year trends. For metric movement, use compare + where_compare instead of fetching capped rows and comparing manually.",
        QueryRequest,
        "Rows, pagination information, optional digest, and optional attribution references.",
        "validation_error", "unknown_concept", "query_too_expensive", "schema_drift", "db_error",
        examples=_QUERY_ONTOLOGY_EXAMPLES,
    ),
    _tool(
        "invoke_action",
        "Run a permissioned action on an ontology instance.",
        "Use for an explicitly defined read or write action after calling get_ontology_entity on the target concept; dry-run before consequential writes.",
        InvokeActionRequest,
        "Action result, or an approval / idempotency outcome for protected operations.",
        "validation_error", "unknown_concept", "action_needs_approval", "not_found", "permission_denied", "db_error",
    ),
    _tool(
        "find_entity_paths",
        "Find ontology paths between two object types or Rules [experimental].",
        "Use when a task spans two ontology concepts and you need the valid typed semantic path.",
        RelateRequest,
        "Relationship paths and their metadata between the requested concepts.",
        "validation_error", "unknown_concept", "ambiguous_concept", "db_error",
    ),
    _tool(
        "inspect_abox",
        "Inspect A-Box data shape for one object type using sample rows, property statistics, or distinct values.",
        "Use mode=sample to inspect example rows, mode=stats before filtering/grouping numeric or date fields, and mode=values before using categorical values; never guess enum values.",
        InspectAboxRequest,
        "Sample instance rows, property statistics, or distinct values depending on the requested mode.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
    ),
    _tool(
        "plan_abox_query",
        "Compile an analytical intent into validated candidate query DSLs.",
        "Prefer for analytical or multi-concept questions instead of hand-writing a query. Provide explicit structured hints: concepts, path, group_by, aggregate, where, having, compare, where_compare, top_n, order_by, limit, or workflow. having keys must be aggregate aliases. If a short field name is not directly resolvable, plan_abox_query returns candidate dotted paths for the agent to choose and retry. Use get_ontology_entity or inspect_abox for field details.",
        PlanQueryRequest,
        "Candidate DSL queries, workflow steps, or structured cannot_plan details with candidate paths for unresolved ambiguity.",
        "validation_error", "unknown_concept", "query_too_expensive", "db_error",
        examples=_PLAN_QUERY_EXAMPLES,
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
    _tool(
        "evaluate_rule",
        "Deterministically evaluate one executable T-Box Rule [experimental] against the current A-Box.",
        "After expanding a Rule [experimental], use only when it has an implementation. Semantic-only Rules provide business context but cannot be deterministically evaluated.",
        EvaluateRuleRequest,
        "Rule [experimental] matches or scoped decision states, with optional evidence and an execution explanation.",
        "validation_error",
        "unknown_rule",
        "rule_not_executable",
        "rule_input_missing",
        "rule_input_invalid",
        "rule_dependency_cycle",
        "rule_backend_unsupported",
        "rule_scope_invalid",
        "rule_evaluation_incomplete",
        "db_error",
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


def demo_tool_specs(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> list[dict]:
    """Build OpenAI-compatible function specs for the reference Demo Agent."""
    return [
        {
            "type": "function",
            "function": {
                "name": contract.name,
                "description": (
                    f"{contract.summary} When to use: {contract.when_to_use}"
                    f"{_compact_example_text(contract.examples)}"
                ),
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
