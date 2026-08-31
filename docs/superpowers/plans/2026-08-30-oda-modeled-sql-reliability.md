# ODA Modeled SQL Reliability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make T-Box-backed Modeled SQL queries diagnosable and reliable without adding a second schema or weakening public semantic-query boundaries.

**Architecture:** Extend drift validation with compiler-executed Link probes, serialize query/inspection capabilities from the existing T-Box plus compiler policy, and provide structured repair classes to the agent. Preserve T-Box as the only semantic schema and Modeled SQL as the sole public query language.

**Tech Stack:** Python 3.12, SQLAlchemy, SQLGlot, Pydantic, pytest, PostgreSQL Chinook integration fixture.

**Spec:** `docs/SPEC.md` and the approved 2026-08-30 reliability design in this task.

## Global Constraints

- Do not add a custom query DSL, a persistent semantic IR, or a Link authoring schema.
- Do not expose `__oda_*` columns, bridge CTE names, physical SQL, connection data, or source expressions through the public tool surface.
- Keep the public relationship grammar as `source.link = target_alias`; preserve INNER/LEFT-only relationship joins.
- New behavior starts with a failing test and ends with focused plus relevant regression tests.

---

### Task 1: Verify executable T-Box Links in drift checks

**Files:**
- Modify: `src/oda/tbox/drift.py`
- Modify: `src/oda/transport/cli/main.py`
- Modify: `tests/test_drift.py`
- Modify: `tests/test_cli.py`

**Interfaces:**
- Consumes: `TBox`, `SemanticCatalog`, `QueryConfig`, SQLAlchemy `Engine`.
- Produces: `check_executable_links(engine, catalog, query_config) -> list[MappingIssue]` and a `drift-check` path that includes both structural and executable issues.

- [ ] Write a failing integration test whose through Link has real tables/columns but an invalid generated physical query; assert a `MappingIssue` identifies the semantic Link path.
- [ ] Run `uv run pytest tests/test_drift.py -q` and verify the new test fails before implementation.
- [ ] Implement one bounded semantic probe per unique catalog Navigation: `SELECT COUNT(*) AS link_probe FROM Source AS s JOIN Target AS t ON s.link = t LIMIT 1`, then parse, validate, rewrite, and execute it privately. Convert only safe `OdaError` code/message into `MappingIssue(path, "unexecutable_link", ...)`.
- [ ] Make CLI `drift-check` compile the semantic catalog and include executable Link issues in its existing JSON/human output.
- [ ] Re-run `uv run pytest tests/test_drift.py tests/test_cli.py -q` and `uv run oda drift-check --tbox examples/chinook/tbox.yaml --abox ... --json`.

### Task 2: Publish generated public query and inspection capabilities

**Files:**
- Modify: `src/oda/abox/exploration.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `src/oda/agent/prompts.py`
- Modify: `tests/test_exploration.py`
- Modify: `tests/test_tool_contracts.py`
- Modify: `tests/test_demo_agent.py`

**Interfaces:**
- Consumes: public T-Box Properties and catalog columns.
- Produces: property metadata containing `capabilities: {query, inspect}` without source mappings.

- [ ] Write a failing test proving a physical-column Property and expression Property receive different `inspect.values` capability, while neither leaks `source`.
- [ ] Run the focused exploration/contract tests and verify failure.
- [ ] Derive `query: ["select", "filter", "group", "aggregate"]` and `inspect` modes from the property type and source shape. Expression and JSON Properties omit `values`; all public Properties keep `sample` and compatible `stats` behavior.
- [ ] Update tool contracts and system prompt to require checking returned capabilities before `inspect_abox(values)` and to describe the INNER/LEFT-only query profile.
- [ ] Re-run focused tests and verify public T-Box expansion remains mapping-free.

### Task 3: Give every recoverable failure a machine-readable repair class

**Files:**
- Modify: `src/oda/abox/exploration.py`
- Modify: `src/oda/errors.py`
- Modify: `src/oda/abox/modeled_sql/validate.py`
- Modify: `tests/test_exploration.py`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_tool_contracts.py`

**Interfaces:**
- Consumes: `OdaError(code, message, hint, details)`.
- Produces: stable `details.repair_class` values for inspection limits, unsupported values enumeration, join profile violations, projection aliases, and safe physical-execution failures.

- [ ] Write failing tests for `expression_property_values_unsupported`, `relationship_join_kind_required`, and a safe physical error detail that contains no SQL text.
- [ ] Run focused tests and verify they fail for missing repair classes/details.
- [ ] Centralize safe details construction: preserve SQLSTATE only as a code, add `failure_stage: "physical_execution"`, and never serialize SQL, database messages, DSNs, or mappings.
- [ ] Make exploration attach repair classes to its own `OdaError`s; extend validator mapping for join-kind failures.
- [ ] Re-run focused tests plus API/tool-contract regressions.

### Task 4: Make agent retries targeted and bounded

**Files:**
- Modify: `src/oda/agent/prompts.py`
- Modify: `src/oda/agent/tool_runner.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_demo_trace_report.py`

**Interfaces:**
- Consumes: tool `error.details.repair_class` and returned property capabilities.
- Produces: one targeted retry instruction and a trace report retaining every repair class and terminal state.

- [ ] Write a failing scripted-agent test: after `relationship_join_kind_required`, it receives the INNER/LEFT correction; after `schema_drift`, it is told not to retry equivalent Links; after expression-values failure, it is redirected to stats/sample.
- [ ] Run the scripted test and verify failure.
- [ ] Add repair-class-specific guidance to the tool-result adapter and prompt; retain the existing rule forbidding repeated identical calls and cap equivalent retries at one.
- [ ] Add deterministic recipes for scalar comparison with a subquery/CTE and through Link analysis; do not permit CROSS JOIN or direct physical equality between Models.
- [ ] Re-run agent and trace-report tests.

### Task 5: Turn Chinook evaluation into a reliability gate

**Files:**
- Modify: `examples/chinook/eval_demo.py`
- Modify: `tests/test_chinook_objective_questions.py`
- Modify: `tests/test_demo_trace_report.py`
- Modify: `docs/MODELED_SQL_RECIPES.md`

**Interfaces:**
- Consumes: trace records with error codes, repair classes, terminal outcomes, and tool counts.
- Produces: deterministic summary counters and documented release thresholds for objective/analysis suites.

- [ ] Write failing report tests for repair-class histograms and `answer_after_turn_budget` counts.
- [ ] Run report tests and verify the missing summary fields fail.
- [ ] Serialize per-class failure/repair counts and terminal-quality risks; document the gate: objective has no unrepaired or turn-budget answers; analysis has no schema drift/unrepaired failures and at most two turn-budget answers.
- [ ] Re-run report tests and the complete targeted test suite.
- [ ] Run both live 30-question suites against Chinook, publish JSON reports, compare counts with the baseline, and record only factual outcomes.
