"""MCP transport: ontology service tools over the Model Context Protocol.

Exposes one MCP server (FastMCP); the SPEC §8
envelope is the tool result so agents can read errors as data.
"""

from __future__ import annotations

from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from ..application.service import OdaService
from ..context.recall.index import OntologyKind
from .rest.envelope import guard

INSTRUCTIONS = (
    "Oda: an ontology-driven agent service. The T-Box describes the "
    "domain's object types, properties, links, and actions.\n\n"
    "Use recall_ontology to discover which concepts are relevant to the "
    "current task (exact match plus semantic similarity over the T-Box). "
    "Use expand to get a concept's full definition. Use query_ontology to "
    "fetch instance data with a structured query, and invoke_action to run "
    "a permissioned operation. Use ontology_domains for the opt-in domain "
    "index."
)


def create_mcp(service: OdaService, host: str = "127.0.0.1", port: int = 8001) -> FastMCP:
    mcp = FastMCP("oda", instructions=INSTRUCTIONS, host=host, port=port)

    def invoke_tool(tool: str, callback):
        with service.admit_tool(tool):
            return callback()

    @mcp.tool()
    @guard
    def recall_ontology(
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        kinds: Optional[list[OntologyKind]] = None,
    ) -> dict:
        """Discover relevant T-Box concepts (exact + semantic, hybrid)."""
        return invoke_tool(
            "recall_ontology",
            lambda: service.recall(
                query, top_k=top_k, domain=domain,
                threshold=threshold, token_budget=token_budget, kinds=kinds,
            ),
        )

    @mcp.tool()
    @guard
    def expand(concept: str, kind: Optional[OntologyKind] = None) -> dict:
        """Return the full definition of an object type or Rule."""
        return invoke_tool("expand", lambda: service.expand(concept, kind))

    @mcp.tool()
    @guard
    def query_ontology(
        query: dict,
        cursor: Optional[str] = None,
        digest: bool = True,
        include_refs: bool = False,
    ) -> dict:
        """Fetch A-Box instances with a structured JSON query (optional digest
        and answer-level attribution refs). In aggregate queries, use where for
        raw field filters and having only for aggregate aliases. DSL examples:
        group_by [{"date_bucket": {"property": "invoice_date", "grain": "month",
        "alias": "invoice_month"}}] for trends; where {"invoice_lines":
        {"$exists": true}} or {"$empty": true} for relationship presence;
        aggregate [{"function": "median", "property": "total"}] for medians;
        top_n with partition_by group keys and order_by aggregate aliases for
        top-N-per-group."""
        return invoke_tool(
            "query_ontology",
            lambda: service.query(query, cursor=cursor, digest=digest, include_refs=include_refs),
        )

    @mcp.tool()
    @guard
    def invoke_action(
        concept: str,
        action: str,
        key: Any,
        args: Optional[dict] = None,
        idempotency_key: Optional[str] = None,
        dry_run: bool = False,
        approval_id: Optional[int] = None,
    ) -> dict:
        """Run a permissioned action on an instance (write actions gated).
        dry_run previews SQL effects (rolled back) or the HTTP request,
        without executing or approving."""
        return invoke_tool(
            "invoke_action",
            lambda: service.invoke_action(
                concept,
                action,
                key,
                args,
                idempotency_key=idempotency_key,
                approval_id=approval_id,
                dry_run=dry_run,
            ),
        )

    @mcp.tool()
    @guard
    def ontology_domains() -> dict:
        """Return the opt-in domain index (domain names and descriptions)."""
        return invoke_tool("ontology_domains", service.domains)

    @mcp.tool()
    @guard
    def relate(
        concept_a: str,
        concept_b: str,
        kind_a: Optional[OntologyKind] = None,
        kind_b: Optional[OntologyKind] = None,
    ) -> dict:
        """Find paths between object types or Rules (with instance counts)."""
        return invoke_tool(
            "relate",
            lambda: service.relate(concept_a, concept_b, kind_a, kind_b),
        )

    @mcp.tool()
    @guard
    def property_values(concept: str, property: Optional[str] = None, limit: int = 50) -> dict:
        """Distinct values of a property (or all scalar properties) with counts."""
        return invoke_tool("property_values", lambda: service.property_values(concept, property, limit))

    @mcp.tool()
    @guard
    def sample(concept: str, limit: int = 5) -> dict:
        """Return a few real instances of a concept (data shape and example values)."""
        return invoke_tool("sample", lambda: service.sample(concept, limit))

    @mcp.tool()
    @guard
    def plan_query(intent: str, hints: Optional[dict] = None) -> dict:
        """Compile an intent (+ optional anchors) into validated candidate DSLs.
        Hints support concepts, path, group_by, aggregate, filter, top_n,
        order_by, limit, and workflow; hints.path must be a list of concept
        names, while dotted strings are property paths. Use expand,
        column_stats, or sample for field details. Example top_n hint:
        {"partition_by": ["track.genre.name"], "order_by": [{"property": "sold",
        "direction": "desc"}], "per_group": 5}."""
        return invoke_tool("plan_query", lambda: service.plan_query(intent, hints))

    @mcp.tool()
    @guard
    def evaluate_rule(
        rule: str,
        inputs: Optional[dict] = None,
        subjects: Optional[list[dict]] = None,
        limit: Optional[int] = None,
        cursor: Optional[str] = None,
        include_evidence: bool = True,
        explain: bool = False,
    ) -> dict:
        """Evaluate one executable Rule after expanding its definition.

        Semantic-only Rules are business context and cannot be deterministically
        evaluated.
        """
        return invoke_tool(
            "evaluate_rule",
            lambda: service.evaluate_rule(
                rule=rule,
                inputs=inputs or {},
                subjects=subjects,
                limit=limit,
                cursor=cursor,
                include_evidence=include_evidence,
                explain=explain,
            ),
        )

    @mcp.tool()
    @guard
    def property_lookup(property: str) -> dict:
        """Reverse T-Box index: which object types declare this property."""
        return invoke_tool("property_lookup", lambda: service.property_lookup(property))

    @mcp.tool()
    @guard
    def list_concepts(
        domain: Optional[str] = None, kind: Optional[OntologyKind] = None
    ) -> dict:
        """List object types or Rules, optionally within one domain."""
        return invoke_tool("list_concepts", lambda: service.list_concepts(domain, kind))

    @mcp.tool()
    @guard
    def column_stats(concept: str, property: Optional[str] = None) -> dict:
        """Data-shape statistics (rows/non-null/distinct/min/max/avg)."""
        return invoke_tool("column_stats", lambda: service.column_stats(concept, property))

    return mcp
