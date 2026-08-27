"""MCP transport: ontology service tools over the Model Context Protocol.

Exposes one MCP server (FastMCP); the SPEC §8
envelope is the tool result so agents can read errors as data.
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from mcp.server.fastmcp import FastMCP

from ..application.service import OdaService
from ..context.recall.index import OntologyKind
from .rest.envelope import guard
from .tool_arguments import normalize_tool_arguments

INSTRUCTIONS = (
    "Oda: an ontology-driven agent service. The T-Box describes the "
    "domain's object types, properties, links, and actions.\n\n"
    "Use find_ontology_entities to discover which concepts are relevant to the "
    "current task (exact match plus semantic similarity over the T-Box). "
    "Use get_ontology_entity to get a concept's full definition. Use query_abox to "
    "fetch instance data with a structured query, and invoke_action to run "
    "a permissioned operation. Use list_ontology_entities(include_domains=True) "
    "for the domain index. Use inspect_abox to inspect samples, property stats, "
    "or distinct values."
)


def create_mcp(service: OdaService, host: str = "127.0.0.1", port: int = 8001) -> FastMCP:
    mcp = FastMCP("oda", instructions=INSTRUCTIONS, host=host, port=port)

    def invoke_tool(tool: str, arguments: dict, callback):
        arguments = normalize_tool_arguments(tool, arguments)
        with service.admit_tool(tool):
            return callback(arguments)

    @mcp.tool()
    @guard
    def find_ontology_entities(
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        kinds: Optional[list[OntologyKind]] = None,
    ) -> dict:
        """Discover relevant T-Box concepts (exact + semantic, hybrid)."""
        return invoke_tool(
            "find_ontology_entities",
            {"query": query, "top_k": top_k, "domain": domain,
             "threshold": threshold, "token_budget": token_budget, "kinds": kinds},
            lambda arguments: service.recall(**arguments),
        )

    @mcp.tool()
    @guard
    def get_ontology_entity(concept: str, kind: Optional[OntologyKind] = None) -> dict:
        """Return the full definition of an object type or Rule [experimental]."""
        return invoke_tool(
            "get_ontology_entity", {"concept": concept, "kind": kind},
            lambda arguments: service.expand(arguments["concept"], arguments.get("kind")),
        )

    @mcp.tool()
    @guard
    def query_abox(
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
            "query_abox",
            {"query": query, "cursor": cursor, "digest": digest, "include_refs": include_refs},
            lambda arguments: service.query(
                arguments["query"], cursor=arguments.get("cursor"),
                digest=arguments.get("digest", True),
                include_refs=arguments.get("include_refs", False),
            ),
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
            {"concept": concept, "action": action, "key": key, "args": args,
             "idempotency_key": idempotency_key, "approval_id": approval_id,
             "dry_run": dry_run},
            lambda arguments: service.invoke_action(
                arguments["concept"], arguments["action"], arguments["key"],
                arguments.get("args"), arguments.get("idempotency_key"),
                arguments.get("approval_id"), dry_run=arguments.get("dry_run", False),
            ),
        )

    @mcp.tool()
    @guard
    def find_entity_paths(
        concept_a: str,
        concept_b: str,
        kind_a: Optional[OntologyKind] = None,
        kind_b: Optional[OntologyKind] = None,
    ) -> dict:
        """Find paths between object types or Rules [experimental] (with instance counts)."""
        return invoke_tool(
            "find_entity_paths",
            {"concept_a": concept_a, "concept_b": concept_b, "kind_a": kind_a, "kind_b": kind_b},
            lambda arguments: service.relate(
                arguments["concept_a"], arguments["concept_b"],
                arguments.get("kind_a"), arguments.get("kind_b"),
            ),
        )

    @mcp.tool()
    @guard
    def inspect_abox(
        mode: Literal["sample", "stats", "values"],
        concept: str,
        property: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> dict:
        """Inspect A-Box data shape: sample rows, property stats, or distinct values."""
        def run(arguments: dict) -> dict:
            if arguments["mode"] == "sample":
                return service.sample(arguments["concept"], arguments.get("limit"))
            if arguments["mode"] == "stats":
                return service.profile_property_stats(
                    arguments["concept"], arguments.get("property")
                )
            return service.profile_property_values(
                arguments["concept"], arguments.get("property"), arguments.get("limit")
            )

        return invoke_tool(
            "inspect_abox", {"mode": mode, "concept": concept, "property": property, "limit": limit}, run
        )

    @mcp.tool()
    @guard
    def plan_abox_query(intent: str, hints: Optional[dict] = None) -> dict:
        """Compile an intent (+ optional anchors) into validated candidate DSLs.
        Hints support concepts, path, group_by, aggregate, where, having, top_n,
        order_by, limit, and workflow; having uses aggregate aliases, and hints.path must be a list of concept
        names, while dotted strings are property paths. Use get_ontology_entity
        or inspect_abox for field details. Example top_n hint:
        {"partition_by": ["track.genre.name"], "order_by": [{"property": "sold",
        "direction": "desc"}], "per_group": 5}."""
        return invoke_tool(
            "plan_abox_query", {"intent": intent, "hints": hints},
            lambda arguments: service.plan_abox_query(
                arguments["intent"], arguments.get("hints")
            ),
        )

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
        """Evaluate one executable Rule [experimental] after expanding its definition.

        Semantic-only Rules are business context and cannot be deterministically
        evaluated.
        """
        return invoke_tool(
            "evaluate_rule",
            {"rule": rule, "inputs": inputs, "subjects": subjects, "limit": limit,
             "cursor": cursor, "include_evidence": include_evidence, "explain": explain},
            lambda arguments: service.evaluate_rule(
                rule=arguments["rule"], inputs=arguments.get("inputs", {}),
                subjects=arguments.get("subjects"), limit=arguments.get("limit"),
                cursor=arguments.get("cursor"),
                include_evidence=arguments.get("include_evidence", True),
                explain=arguments.get("explain", False),
            ),
        )

    @mcp.tool()
    @guard
    def find_properties(property: str) -> dict:
        """Reverse T-Box index: which object types declare this property."""
        return invoke_tool(
            "find_properties", {"property": property},
            lambda arguments: service.find_properties(arguments["property"]),
        )

    @mcp.tool()
    @guard
    def list_ontology_entities(
        domain: Optional[str] = None,
        kind: Optional[OntologyKind] = None,
        include_domains: bool = False,
    ) -> dict:
        """List domains, object types, or Rules [experimental]."""
        def run(arguments: dict) -> dict:
            result = service.list_ontology_entities(
                arguments.get("domain"), arguments.get("kind")
            )
            if arguments.get("include_domains"):
                result = {**result, **service.domains()}
            return result

        return invoke_tool(
            "list_ontology_entities",
            {"domain": domain, "kind": kind, "include_domains": include_domains},
            run,
        )

    return mcp
