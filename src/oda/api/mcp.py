"""MCP transport: the same five tools over the Model Context Protocol.

Exposes one MCP server (FastMCP) with the five tools; the SPEC §8
envelope is the tool result so agents can read errors as data.
"""

from __future__ import annotations

from typing import Any, Optional

from mcp.server.fastmcp import FastMCP

from ..service import OdaService
from .envelope import guard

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

    @mcp.tool()
    @guard
    def recall_ontology(
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
    ) -> dict:
        """Discover relevant T-Box concepts (exact + semantic, hybrid)."""
        return service.recall(
            query,
            top_k=top_k,
            domain=domain,
            threshold=threshold,
            token_budget=token_budget,
        )

    @mcp.tool()
    @guard
    def expand(concept: str) -> dict:
        """Return the full definition of an object type."""
        return service.expand(concept)

    @mcp.tool()
    @guard
    def query_ontology(
        query: dict,
        cursor: Optional[str] = None,
        digest: bool = True,
        include_refs: bool = False,
    ) -> dict:
        """Fetch A-Box instances with a structured JSON query (optional digest
        and answer-level attribution refs)."""
        return service.query(
            query, cursor=cursor, digest=digest, include_refs=include_refs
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
    ) -> dict:
        """Run a permissioned action on an instance (write actions gated).
        dry_run previews SQL effects (rolled back) or the HTTP request,
        without executing or approving."""
        return service.invoke_action(
            concept, action, key, args,
            idempotency_key=idempotency_key, dry_run=dry_run,
        )

    @mcp.tool()
    @guard
    def ontology_domains() -> dict:
        """Return the opt-in domain index (domain names and descriptions)."""
        return service.domains()

    @mcp.tool()
    @guard
    def relate(concept_a: str, concept_b: str) -> dict:
        """Find the link paths between two T-Box concepts (with instance counts)."""
        return service.relate(concept_a, concept_b)

    @mcp.tool()
    @guard
    def property_values(concept: str, property: Optional[str] = None, limit: int = 50) -> dict:
        """Distinct values of a property (or all scalar properties) with counts."""
        return service.property_values(concept, property, limit)

    @mcp.tool()
    @guard
    def sample(concept: str, limit: int = 5) -> dict:
        """Return a few real instances of a concept (data shape and example values)."""
        return service.sample(concept, limit)

    @mcp.tool()
    @guard
    def plan_query(intent: str, hints: Optional[dict] = None) -> dict:
        """Compile an intent (+ optional anchors) into validated candidate DSLs."""
        return service.plan_query(intent, hints)

    @mcp.tool()
    @guard
    def verify(query: dict, claims: list) -> dict:
        """Re-run a query and check asserted claims against the result."""
        return service.verify(query, claims)

    @mcp.tool()
    @guard
    def property_lookup(property: str) -> dict:
        """Reverse T-Box index: which object types declare this property."""
        return service.property_lookup(property)

    @mcp.tool()
    @guard
    def list_concepts(domain: Optional[str] = None) -> dict:
        """All object types (optionally within one domain) with one-liners."""
        return service.list_concepts(domain)

    @mcp.tool()
    @guard
    def column_stats(concept: str, property: Optional[str] = None) -> dict:
        """Data-shape statistics (rows/non-null/distinct/min/max/avg)."""
        return service.column_stats(concept, property)

    return mcp
