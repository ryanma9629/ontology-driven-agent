# Agent-agnostic service with dual MCP transport (SaaS + self-hosted)

ontology-driven-agent does not host its own agent and does not sell one. It is an agent-agnostic ontology service that any agent integrates with by *pulling* content through the Oda tool contract. The core interaction is pull, not push: the agent calls tools such as `find_ontology_entities`, `get_ontology_entity`, `get_modeled_sql_recipe`, and `query_abox`, then places results into its own context, because push-style automatic injection requires controlling the agent's loop, which is impossible across arbitrary third-party agents.

## Consequences

- Integration surface: one MCP server over both streamable HTTP (remote) and stdio (local), backed by the same REST API. Both transports expose the same agent-facing tool contracts.
- Deployment: SaaS multi-tenant **and** a self-hostable image, because the A-Box is the customer's existing PostgreSQL and many customers will not expose a production database to an external service.
- A minimal reference agent harness ships as a demo and integration example, not as a product line; it also serves to validate whether push-style injection deserves a place in v2.
