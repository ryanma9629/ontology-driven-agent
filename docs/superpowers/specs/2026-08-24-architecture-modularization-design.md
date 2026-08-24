# Oda Architecture Modularization Design

## Goal

Refactor the internal package layout so Oda remains a transport-agnostic
ontology service with MCP as its primary agent integration, while separating
application orchestration, the reference agent, transports, and runtime
support. The refactor must preserve existing MCP, REST, CLI, Web, and public
Python import behavior.

## Scope

This is an internal modularization. It does not add tools, alter tool
semantics, change the query DSL, change the T-Box schema, or migrate A-Box
storage.

The canonical runtime layout separates T-Box, A-Box, context assembly,
application orchestration, reference agent, transports, and runtime support.

## Target Architecture

```text
transport / agent
        |
        v
application
   |          |
   v          v
context      abox
   \          /
    v        v
      tbox / runtime
```

Dependencies point downward only:

- `transport` uses `application` public APIs and `runtime` configuration.
- `agent` uses only `application.OdaService` and its public tool APIs.
- `application` uses `tbox`, `abox`, `context`, and `runtime`; it never
  imports `agent` or `transport`.
- `tbox`, `abox`, `context`, and `runtime` remain reusable lower-level packages.

### Application layer

Introduce `oda/application/` as the transport-independent ontology service
application layer:

```text
application/
  service.py       OdaService facade: construction, stable public tool API,
                   dependency wiring and delegation only.
  feedback.py      recall/question/error feedback operations.
  readiness.py     database and pgvector readiness checks.
  admission.py     request admission and concurrency limits.
```

`OdaService` remains the stable application-facing object used by MCP, REST,
the reference agent, and embedded Python users. It is a thin facade rather
than the location of every implementation detail.

### A-Box and context layers

```text
abox/
  query/           query DSL, SQL rewrite, and PostgreSQL executor.
  actions/         action persistence plus SQL/HTTP action execution.
  exploration.py   expand, sample, property lookup, property values and
                   column statistics.

context/
  recall/          T-Box exact/semantic recall and embedders.
  planning.py      plan_query validation and dependent query-workflow
                   compilation.
  relate.py        T-Box relationship path discovery.
  verify.py        query result claim verification.
  digest.py        result summaries for agent context.
```

### Reference agent

Introduce `oda/agent/` for the repository's reference consumer of the
ontology service:

```text
agent/
  chat.py          OpenAI-compatible ChatClient and ChatResult.
  conversation.py  Conversation and DemoAgent state and tool loop.
  tool_runner.py   LLM tool-call dispatch and dependent workflow execution.
  trace.py         TracePrinter and trace-payload formatting.
  prompts.py       SYSTEM_PROMPT and tool-use guidance.
```

This package is a reusable agent adapter and test/reference implementation;
it is not part of the MCP service contract. It must not load T-Box files,
issue SQL directly, or implement approvals.

### Transport and runtime layers

```text
transport/
  rest/            REST FastAPI application and response envelope.
  mcp.py           MCP server adapter.
  web/             Web Demo FastAPI application and static assets.
  cli/
    main.py        argparse construction and command dispatch.

runtime/
  config.py        application configuration.
  tenants.py       per-tenant service construction and resolution.
  metrics.py       metrics registry and rendering.
  tracing.py       OpenTelemetry tracing access.
```

CLI, REST, MCP, and Web implementations live under `oda.transport`; runtime
configuration, tenant resolution, metrics, and tracing live under
`oda.runtime`.

## Public Contract

The project has no legacy Python import contract at this stage. Internal and
test code use canonical package paths directly, and the package root exposes
only the CLI `main` convenience imported from `oda.transport.cli.main`.

The following external contracts are invariant throughout the migration:

- MCP tool names, descriptions, schemas, and envelopes;
- REST routes and envelopes;
- CLI command names and options;
- Web routes and trace event schema;
- T-Box YAML schema and query DSL;
- existing A-Box mappings and PostgreSQL behavior.

## Migration Sequence

1. Create `application/` and extract pure implementation responsibilities
   from the old root service module; reduce `OdaService` to the facade.
2. Create `agent/` and split `demo.py` into chat, prompt, tool execution,
   conversation, and trace modules.
3. Move CLI implementation into `transport/cli/`.
4. Move REST, MCP, and Web implementations into `transport/`; retain the
   current routes and external protocol behavior.
5. Move configuration, tenant resolution, admission, metrics, and tracing
   into `runtime/`, using compatibility re-exports only where existing users
   import them.

Each step is independently releasable. No step combines package movement with
a behavioral product change.

## Validation

Every extraction must add or preserve boundary coverage for:

- identity of the legacy and new Python imports;
- public `OdaService` tools and their structured errors;
- generated agent-facing tool contracts;
- MCP tool schemas and invocation behavior;
- REST routes and envelopes;
- CLI command help and behavior;
- Demo conversation/trace behavior;
- Web chat, trace, and SSE behavior.

The acceptance gate for each task is the complete test suite, contract check,
Python compilation, and whitespace/conflict-marker diff checks.

## Non-goals

- Replacing MCP with an agent runtime or framework;
- removing the reference Agent Demo;
- changing public tool contracts;
- changing ontology or A-Box product capabilities;
- a one-shot directory rewrite.
