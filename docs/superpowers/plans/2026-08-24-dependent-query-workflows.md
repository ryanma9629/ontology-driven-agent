# Dependent query workflows Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Compile and execute validated, data-dependent query workflows without leaking unfinished reasoning as answers.

**Architecture:** `plan_query` gains an optional declarative workflow format made of validated query steps and scalar bindings. The service returns DSL only; the Demo Agent executes ready steps in dependency order and supplies a constrained terminal response when evidence is missing.

**Tech Stack:** Python 3.12, Pydantic v2, existing Oda query DSL, pytest.

**Spec:** `docs/superpowers/specs/2026-08-24-dependent-query-workflows-design.md`

## Global Constraints

- Preserve the existing `plan_query(...)->{candidates: [...]}` contract.
- Keep all production behavior T-Box driven; Chinook is test data only.
- Bind only scalar row fields from successful predecessor results.
- Do not introduce storage, SQL interpolation, or dependencies.

### Task 1: Validate and compile workflow hints

**Files:** `src/oda/plan.py`, `src/oda/service.py`, `tests/test_plan.py`

- [ ] Write failing tests for a two-step workflow, invalid dependency, and an invalid binding path.
- [ ] Add Pydantic workflow-step, binding, and workflow hint models.
- [ ] Compile every step through the existing property-path and `Query` validation path; return normalized executable DSLs plus dependencies and bindings.
- [ ] Run `pytest -q tests/test_plan.py`.

### Task 2: Execute declarative workflows in the Demo Agent

**Files:** `src/oda/demo.py`, `tests/test_demo_agent.py`

- [ ] Write failing tests showing dependent calls execute after their predecessor and receive a scalar binding.
- [ ] Add a small workflow executor that topologically schedules ready query steps, preserves independent parallelism, and returns a structured failure for missing bindings.
- [ ] Add a no-tools terminal prompt that prohibits planning language and names incomplete workflow steps.
- [ ] Run `pytest -q tests/test_demo_agent.py`.

### Task 3: Contract and integration verification

**Files:** `src/oda/api/contracts.py`, generated docs, `tests/test_tool_contracts.py`, `tests/test_plan.py`, `tests/test_demo_agent.py`

- [ ] Document workflow input/output semantics in the canonical plan-query contract.
- [ ] Regenerate `docs/TOOLS.md` and `docs/generated/tool-contracts.json`.
- [ ] Run focused tests, `oda docs check`, and the required PostgreSQL full suite.
