"""MCP transport: ontology service tools over the Model Context Protocol.

Exposes one MCP server (FastMCP); the SPEC §8
envelope is the tool result so agents can read errors as data.
"""

from __future__ import annotations

from typing import Any, Literal, Optional
from urllib.parse import urlsplit

from mcp.server.fastmcp import FastMCP
from mcp.server.auth.settings import AuthSettings

from ..application.service import OdaService
from ..runtime.action_auth import EnterpriseActionAuth
from ..context.recall.index import OntologyKind
from .rest.envelope import guard
from .rest.contracts import tool_description
from .results import QueryToolResult
from .tool_arguments import normalize_tool_arguments

INSTRUCTIONS = (
    "Oda: an ontology-driven agent service. The T-Box describes the "
    "domain's object types, properties, links, and actions.\n\n"
    "Use find_ontology_entities to discover which concepts are relevant to the "
    "current task (exact match plus semantic similarity over the T-Box). "
    "Use get_ontology_entity to get a concept's full definition and get_modeled_sql_recipe "
    "for a supported query shape after T-Box discovery. For a multi-Model route, call "
    "find_entity_paths first and pass its ordered public Link names as link_path to the recipe tool. Use query_abox to "
    "fetch instance data with Modeled SQL, and invoke_action to run "
    "a permissioned operation. Use list_ontology_entities(include_domains=True) "
    "for the domain index. Use inspect_abox to inspect samples, property stats, "
    "or distinct values."
)


def create_mcp(
    service: OdaService, host: str = "127.0.0.1", port: int = 8001, *,
    employee_auth: EnterpriseActionAuth | None = None, resource_server_url: str | None = None,
    service_api_key: str | None = None,
) -> FastMCP:
    if employee_auth is not None and not resource_server_url:
        raise ValueError("Protected HTTP MCP requires an OAuth resource server URL")
    if resource_server_url is not None and employee_auth is None:
        raise ValueError("OAuth resource server URL requires enterprise Action authentication")
    if service_api_key is not None and employee_auth is None:
        raise ValueError("MCP service API key requires enterprise Action authentication")
    if resource_server_url is not None:
        parsed = urlsplit(resource_server_url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.path != "/mcp"
                or parsed.query or parsed.fragment or parsed.username or parsed.password):
            raise ValueError("OAuth resource server URL must be the public HTTPS /mcp endpoint")
    options = {}
    if employee_auth is not None:
        from .mcp_auth import EnterpriseTokenVerifier

        options = {
            "auth": AuthSettings(issuer_url=employee_auth.issuer, resource_server_url=resource_server_url),
            "token_verifier": EnterpriseTokenVerifier(
                employee_auth, service_api_key=service_api_key,
                service_principal=service.action_identity.principal_id,
            ),
        }
    mcp = FastMCP("oda", instructions=INSTRUCTIONS, host=host, port=port, **options)

    def invoke_tool(tool: str, arguments: dict, callback):
        arguments = normalize_tool_arguments(tool, arguments)
        with service.admit_tool(tool):
            return callback(arguments)

    @mcp.tool(description=tool_description("find_ontology_entities"))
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

    @mcp.tool(description=tool_description("get_ontology_entity"))
    @guard
    def get_ontology_entity(concept: str, kind: Optional[OntologyKind] = None) -> dict:
        """Return the full definition of an object type or Rule [experimental]."""
        return invoke_tool(
            "get_ontology_entity", {"concept": concept, "kind": kind},
            lambda arguments: service.expand(arguments["concept"], arguments.get("kind")),
        )

    @mcp.tool(description=tool_description("get_modeled_sql_recipe"))
    @guard
    def get_modeled_sql_recipe(
        recipe: Literal[
            "row_lookup", "grouped_aggregate", "ranked_aggregate", "multi_model_aggregate",
            "segmented_aggregate", "exists", "not_exists",
        ],
        root_model: str,
        link_path: Optional[list[str]] = None,
        evidence_plan: Optional[dict[str, Any]] = None,
    ) -> dict:
        """Return a public Modeled SQL template for one supported query shape."""
        return invoke_tool(
            "get_modeled_sql_recipe",
            {
                "recipe": recipe,
                "root_model": root_model,
                "link_path": link_path,
                "evidence_plan": evidence_plan,
            },
            lambda arguments: service.modeled_sql_recipe(
                arguments["recipe"], arguments["root_model"], arguments.get("link_path"),
                arguments.get("evidence_plan"),
            ),
        )

    @mcp.tool(description=tool_description("query_abox"))
    @guard
    def query_abox(
        sql: str | None = None,
        parameters: Optional[dict] = None,
        digest: bool = True,
        include_refs: bool = False,
        mode: Literal["execute", "validate"] = "execute",
        expected_schema_ver: str | None = None,
        preflight_id: str | None = None,
    ) -> QueryToolResult:
        """Fetch A-Box instances with read-only Modeled SQL and named parameters.

        Use T-Box Model and Property names, explicit aliases, and catalog-defined
        JOIN predicates only. The result contains flat projection aliases and
        optional digest and answer-level attribution references.
        """
        return invoke_tool(
            "query_abox",
            {"sql": sql, "parameters": parameters, "digest": digest, "include_refs": include_refs,
             "mode": mode, "expected_schema_ver": expected_schema_ver, "preflight_id": preflight_id},
            lambda arguments: service.query(
                arguments["sql"], arguments.get("parameters", {}),
                digest=arguments.get("digest", True),
                include_refs=arguments.get("include_refs", False),
                mode=arguments.get("mode", "execute"),
                expected_schema_ver=arguments.get("expected_schema_ver"),
                **({"preflight_id": arguments["preflight_id"]} if arguments.get("preflight_id") else {}),
            ),
        )

    from .mcp_action import register_action_tool
    register_action_tool(mcp, service, employee_auth=employee_auth)

    @mcp.tool(description=tool_description("find_entity_paths"))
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

    @mcp.tool(description=tool_description("inspect_abox"))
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

    @mcp.tool(description=tool_description("find_properties"))
    @guard
    def find_properties(property: str) -> dict:
        """Reverse T-Box index: which object types declare this property."""
        return invoke_tool(
            "find_properties", {"property": property},
            lambda arguments: service.find_properties(arguments["property"]),
        )

    @mcp.tool(description=tool_description("list_ontology_entities"))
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
