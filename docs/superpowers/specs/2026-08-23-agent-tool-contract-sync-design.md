# Agent-facing tool contract synchronization design

## Purpose

Make the public ODA tool contract mechanically consistent across agent-facing
documentation, REST discovery, MCP discovery, and the reference Demo Agent's
function schemas. The immediate objective is
to remove the need to manually keep `docs/TOOLS.md` aligned with the tool
surface while preserving the current REST and MCP implementations.

This design covers the 13 ontology tools. It is independent of any particular
T-Box or the Chinook example.

## Single source of truth

Create `src/oda/api/contracts.py` with an ordered immutable registry of
`ToolContract` records. Each record contains:

- `name`: canonical snake_case agent tool name.
- `summary`: one-line agent-facing purpose.
- `when_to_use`: concise invocation guidance.
- `input_model`: the REST Pydantic request model, or `None` when the tool has
  no inputs.
- `output_description`: stable semantic description of the successful envelope
  data; it does not claim a strict JSON Schema for current `dict` outputs.
- `error_codes`: documented ODA envelope codes a caller should handle.
- `rest_path`: canonical `/tools/<name>` path.
- `mcp_exposed`: whether the contract is exposed by the MCP server.
- `demo_exposed`: whether the contract is exposed to the reference Demo Agent.

The registry is the source for generated agent-facing artifacts and for
building Demo Agent function schemas. It does not become a handler-dispatch
mechanism: REST, MCP, and the Demo Agent retain their existing explicit
execution registrations in this MVP.

## Generated artifacts

One deterministic renderer consumes the registry and produces:

- `docs/TOOLS.md`: readable tool reference, including usage guidance, input
  fields derived from Pydantic JSON Schema, output semantics, error codes, and
  transport availability.
- `docs/generated/tool-contracts.json`: stable machine-readable artifact with
  a versioned top-level envelope and one normalized contract per tool.
- the Demo Agent's in-memory OpenAI-compatible `TOOL_SPECS`, derived from the
  registry's Pydantic input schemas rather than a separately maintained list.

Generation must be deterministic: fixed registry ordering, two-space JSON
indentation, trailing newline, and no timestamps. The renderer must not call a
database, read a T-Box, contact an embedding provider, or start a server.

## CLI and CI contract

Add an `oda docs` command group:

- `oda docs sync` writes both generated artifacts.
- `oda docs check` renders in memory and exits non-zero when either tracked
  artifact differs, naming every stale path without printing a large diff.

The GitHub Actions workflow runs `uv run oda docs check` before the database
integration suite. Local developers use `oda docs sync` after changing a
registry record or request model.

## Consistency checks

Tests verify all of the following:

- canonical registry names equal the public REST `/tools/*` routes, excluding
  the non-tool feedback endpoint;
- contracts marked `mcp_exposed` equal FastMCP's public tool names;
- contracts marked `demo_exposed` equal the reference Demo Agent's function
  names and have JSON parameter schemas equal to the registry-derived schemas;
- each `input_model` is the exact request model used by its REST endpoint;
- `rest_path` uses the canonical route and each contract has a non-empty
  summary, invocation rule, output description, and error-code list;
- generated Markdown and JSON are byte-for-byte current under `oda docs
  check`;
- generated JSON includes no API key, tenant, T-Box, SQL, or data-source
  information.

The check compares source definitions rather than scraping Markdown, so a
manual edit to a generated artifact is reliably detected.

## Error handling

`oda docs sync` reports every written artifact. `oda docs check` returns exit
status 1 only for stale/missing generated artifacts; invalid registry input or
model-schema generation errors return a clear validation error and a non-zero
exit status. Existing service commands and tool envelopes are unchanged.

## Explicit exclusions

- No generation of complete output JSON Schema for current dictionary-shaped
  tool responses.
- No automatic rewrite of `docs/SPEC.md`, README, capability roadmaps, ADRs,
  T-Box schema documentation, or observability/SLO documentation.
- No automatic REST/MCP/Demo handler registration or dispatch generation.
- No new HTTP endpoint, database table, runtime dependency, or external code
  generator.
- No version negotiation or runtime retrieval API for the generated contract.

## Verification

Unit tests cover rendering determinism, Pydantic input-schema extraction, and
stale-artifact detection. Transport tests compare the registry against both
FastAPI and FastMCP registrations. CLI tests cover successful `sync`, clean
`check`, and failed `check` after a generated file is changed. CI executes the
check before the existing required PostgreSQL test job.
