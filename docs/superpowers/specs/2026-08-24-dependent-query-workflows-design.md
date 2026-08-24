# Dependent query workflows design

## Goal

Make multi-hop aggregates and data-dependent follow-up queries reliable for
agents without embedding Chinook concepts in the ontology service.

## Problem

`plan_query` currently validates a single query from LLM-provided hints. It
can discover a concept chain, but uses it only in its rationale. The Demo
Agent can therefore spend its tool budget on invalid `traverse` + aggregate
queries, and its wind-down path can expose a planning sentence as an answer.

## Design

Extend `plan_query` with an optional `workflow` input consisting of ordered,
named query steps. A step has the existing query-planning hints plus an
optional `depends_on` list and bindings. A binding reads a scalar path from a
previous step's selected result and inserts it into a named filter in the
dependent step. The service validates every step's concept/property paths and
all binding references before returning a workflow of executable DSLs.

The response retains `candidates` for backwards compatibility. When workflow
hints are present it additionally returns `workflow: {steps: [...]}`; each
step contains `id`, `dsl`, `depends_on`, and normalized bindings. This is a
declarative plan: the service does not execute data or persist state.

The reference Demo Agent recognizes a returned workflow and executes its
steps in dependency order. Independent ready steps remain parallel; dependent
steps run only after their bindings resolve from successful predecessor query
results. A missing/empty binding produces a clear workflow failure, never a
guessed query. This controller behavior is demo-agent specific; MCP callers
can inspect and execute the same declarative workflow themselves.

For single-query planning, `path` becomes operational validation context. The
planner accepts T-Box dotted property paths such as `track.album.title` for
grouping and aggregation. It never adds `traverse` to an aggregate DSL.

## Agent termination

The Demo Agent reserves its final response turn. A terminal prompt prohibits
planning language and requires either an evidence-grounded answer or a concise
statement that a named workflow step failed. A `wound_down` result therefore
cannot present an unfinished plan as a completed answer.

## Constraints

- No Chinook-specific query rules, concept names, or customer segmentation in
  production code.
- Existing single-query `plan_query` callers and response `candidates` stay
  compatible.
- Workflow bindings transfer only scalar values from successful query rows;
  no SQL, arbitrary expressions, or template interpolation is introduced.
- Every generated DSL still passes `Query.model_validate` before exposure.
- No database tables, persistence, or external dependencies are added.

## Verification

Tests use Chinook only to prove a generic workflow: aggregate
`InvoiceLine.quantity` by `track.album.title`, then use the winning title as a
bound filter for a second aggregate grouped by `invoice.customer.country`.
They also cover invalid binding references, dependency ordering, and a
wind-down response that reports missing evidence rather than a planning
sentence.
