# Agent-Agnostic Query Contract Implementation Plan

**Goal:** Give external MCP/REST agents the same grounded query guidance, deterministic validation, repair requirements, and result metadata as the reference agent.

**Approved design:** The 2026-09-03 project review in this task: first fix the reproduced UNION/through-Link compiler defect and transport guidance mismatch; expose an optional static query preflight; enrich evidence metadata; gate the work with deterministic compiler/result and transport tests. Conversation state stays outside ODA.

**Architecture:** Preserve the nine existing tools. Extend `query_abox` with `mode="execute" | "validate"` (default execute). Both paths use the same parse/validate/rewrite implementation; validate performs no database calls. Carry scope identity on compiler-owned AST metadata rather than reconstructing it from traversal order. Share stateless repair instructions and tool descriptions across transports; leave attempt counting in the client agent.

**Constraints:** No custom DSL, public IR, or second business schema. No public physical SQL, mapping expressions, internal keys, or DSNs. No automatic NL rewriting or mandatory preflight round trip. Keep existing result fields and default execution compatible. Work only in this isolated worktree; retain main's unrelated local files. Do not merge or push as part of implementation.

## Task 1: Stable compiler scope identity

- Files: `src/oda/abox/modeled_sql/validate.py`, `rewrite.py`, `tests/test_modeled_sql_scope_results.py` (new combinatorial/golden tests); existing rewrite/execution suites retained.
- [x] Add a regression compiling and executing two through-Link SELECTs under UNION ALL. Add nested CTE/EXISTS and alias-reuse coverage; expected rows come from independently written physical SQL on the test fixture.
- [x] Observe the existing `a validated through Link join could not be located` failure.
- [x] Set `statement.meta["oda_scope_id"] = scope.scope_id` in `_validate_query` and consume that metadata from the copied AST in rewrite. Never derive identities from `find_all` order.
- [x] Run the complete modeled-SQL validation, relationships, rewrite and execution tests.

## Task 2: Stateless public repair requirements and consistent guidance

- Files: new `src/oda/query_diagnostics.py`; `errors.py`; `agent/tool_runner.py`; `transport/rest/envelope.py`, `contracts.py`; `transport/mcp.py`; diagnostic/contract tests.
- [x] Exercise REST/MCP failures and assert matching `failure_stage`, `repair_class`, and deterministic retry guidance, without per-conversation attempt counts in service output.
- [x] Extract existing repair directives into a service-independent shared module. Use the same definitions in public errors and the demo controller.
- [x] Render MCP tool descriptions from `TOOL_CONTRACTS` through a shared `tool_description(name)` renderer. Preserve real handlers and canonical argument normalization.
- [x] Check actual MCP tool registration, not merely generated markdown.

## Task 3: Public validation mode and evidence metadata

- Files: modeled-SQL validated result type; `application/service.py`; new `transport/results.py`; REST request/route and MCP query handler; demo handler; query/transport tests.
- [x] Add `mode: Literal["execute", "validate"] = "execute"` to canonical QueryRequest, MCP and the service query entrypoint. Invalid modes fail before compilation/execution.
- [x] Keep parse/validate/rewrite in one `_compile_modeled_sql` path used by both modes. Retain inferred output types in the validated query.
- [x] Validation returns `mode="validate"`, `valid=true`, `schema_ver`, public `columns` (name/type), `effective_limit`, and `validation_scope="static"`. It returns no items, physical SQL, or bypass capability; invalid queries use the normal diagnostic error envelope.
- [x] Execution preserves items/truncated/digest/refs and adds `metadata` with schema_ver, columns, effective_limit, truncation_reasons and reference_level (none/query/row). Empty results retain columns. A T-Box hash is not a database snapshot or freshness proof.
- [x] Add optional `expected_schema_ver` to query requests: mismatch rejects before compilation or data access; both modes check it. This is a stateless precondition, not a session.
- [x] Define API response models, including a typed query output envelope, and expose schema/structured output through MCP and the registry. API response models describe envelopes only; output column types come from the compiler.
- [x] Tests prove validation performs zero database I/O, both modes share invalid-input behavior, stale snapshots reject, typed empty results are present, byte/row truncation is explained, and default execution remains compatible.

## Task 4: Deterministic reliability gates and product documentation

- Files: `examples/chinook/eval_demo.py`, `tests/test_demo_trace_report.py`, `.github/workflows/ci.yml`, product docs and generated contracts.
- [x] Correct the trace report's unproven-repair label: later same-tool success is recorded as `later_tool_success`, not proof of a repaired request. Only a matching request after normalization (including parameters, excluding execution-control fields) earns `repaired=true`; changed-query recovery remains explicitly unverified.
- [x] Enable existing required-PostgreSQL tests on push and pull_request as well as manual CI.
- [x] Document optional static validation, public repair requirements, metadata boundaries and the unchanged external-agent ownership of conversations. Update nine-tool counts and client Skill Link syntax; generate TOOLS.md/tool-contracts.json from the registry.
- [x] Run locked core suite, docs check, whitespace checks, and a final independent review. Live model evaluation is not necessary for these deterministic contracts.

## Verification record

Tests exclude the two ZYB example files whose fixture assets are absent from this repository; main has a pre-existing local fix to one of them, which remains untouched. Compiler and service tests use the existing local Chinook PostgreSQL fixture.

- Clean committed baseline (`ab6da1e`, reproduced from a temporary Git archive): **762 passed, 2 failed, 2 warnings**. Both failures were the legacy module-removal helper calling `find_spec` when a parent package no longer exists. The test helper now treats a missing requested module/ancestor as absent, without swallowing unrelated import failures.
- Final core suite with `ODA_REQUIRE_TEST_DB=1`: **797 passed, 2 warnings, no skips**. Existing dependency warnings are FastAPI TestClient/httpx deprecation and MCP/Pydantic settings forward-reference warning.
- `uv run --locked oda docs check` and `git diff --check`: passed.
- Independent read-only review: closed after fixing rejected legacy-argument trace reporting and adding discovery/inspection `schema_ver`. Reviewer separately confirmed Model version round trips; main verification included PostgreSQL discovery and Rule coverage.
- No live model evaluation, business-data migration, merge, commit or push performed.

## Progress

- Plan and interfaces reviewed: default mode and existing fields stay compatible; diagnostics contain no conversation state; validation never invokes execution.

## Review-driven refinements

- Exposed `schema_ver` in discovery and Model/Rule inspection so callers can actually pin the version they inspected.
- Static validation success cannot clear an execution-failure circuit.
- Trace request identity preserves parameter types (`true` is not `1`) and tolerates calls rejected before dispatch.
- Compared real legacy/new REST HTTP serialization for PostgreSQL Decimal values, including digest. They are unchanged; a reviewer suspicion based on a different encoder was withdrawn.
- Kept all nine tools and the existing public Link grammar. New models describe response envelopes only, not a second business schema.
