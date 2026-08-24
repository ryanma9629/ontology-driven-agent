# Application and Reference-Agent Modularization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extract Oda's application service and reference Agent into focused
packages while preserving MCP, REST, CLI, Web, and existing Python imports.

**Architecture:** Move the current `OdaService` implementation to
`oda.application.service` first, leaving `oda.service` as a compatibility
facade. Then extract service capabilities into explicit application modules
and split the reference Agent into `oda.agent`. Transports retain their
existing locations in this phase and consume the new application/agent paths.

**Tech Stack:** Python 3.12, Pydantic, SQLAlchemy, FastAPI, MCP, pytest.

**Spec:** `docs/superpowers/specs/2026-08-24-architecture-modularization-design.md`

## Global Constraints

- Do not change MCP tool names, schemas, or response envelopes.
- Do not change REST routes, CLI command/options, Web routes, trace event
  schema, T-Box YAML, query DSL, or A-Box mappings.
- Preserve `oda.service.OdaService`, `oda.demo` public names, and
  `oda.cli.main` for at least one release cycle.
- New internal imports use `oda.application` or `oda.agent`; only compatibility
  facades import legacy paths.
- Do not commit unless the user explicitly requests a commit.
- Every task ends with its focused tests; the final task runs the complete
  suite, contract check, compilation, and diff checks.

---

### Task 1: Establish package skeletons and compatibility-import contracts

**Files:**
- Create: `src/oda/application/__init__.py`
- Create: `src/oda/application/service.py`
- Create: `src/oda/agent/__init__.py`
- Create: `tests/test_module_compatibility.py`

**Interfaces:**
- Consumes: existing `oda.service.OdaService` and `oda.demo` public names.
- Produces: importable `oda.application.service.OdaService` and the empty
  `oda.agent` package without changing legacy imports.

- [ ] **Step 1: Write failing import-identity tests**

```python
def test_application_service_path_is_compatible_with_legacy_path():
    from oda.application.service import OdaService as application_service
    from oda.service import OdaService as legacy_service

    assert application_service is legacy_service


def test_agent_package_is_importable():
    import oda.agent

    assert oda.agent.__name__ == "oda.agent"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest -q tests/test_module_compatibility.py`

Expected: failure because `oda.application` and `oda.agent` do not exist.

- [ ] **Step 3: Add the temporary package entry points**

Create `application/service.py` as a transitional re-export only:

```python
"""Transitional application-service import path."""

from ..service import OdaService

__all__ = ["OdaService"]
```

Create empty `__init__.py` files. Do not change production callers in this
task; the dependency direction reverses after the implementation moves in
Task 2.

- [ ] **Step 4: Run the focused tests**

Run: `uv run pytest -q tests/test_module_compatibility.py`

Expected: PASS.

### Task 2: Move the OdaService implementation behind the application path

**Files:**
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/service.py`
- Modify: `src/oda/api/app.py`
- Modify: `src/oda/api/mcp.py`
- Modify: `src/oda/cli.py`
- Modify: `src/oda/demo.py`
- Modify: `src/oda/tenants.py`
- Modify: `tests/test_module_compatibility.py`

**Interfaces:**
- Consumes: Task 1 application import path and every current `OdaService`
  public method.
- Produces: the real `OdaService` at `oda.application.service`; legacy
  `oda.service` re-exports `OdaService` and `_action_key_params`.

- [ ] **Step 1: Extend the failing compatibility test to assert the reverse dependency**

```python
def test_legacy_service_module_is_a_compatibility_facade():
    source = Path("src/oda/service.py").read_text(encoding="utf-8")

    assert "from .application.service import OdaService" in source
    assert "class OdaService" not in source
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest -q tests/test_module_compatibility.py -k facade`

Expected: failure because `oda.service` still owns the implementation.

- [ ] **Step 3: Relocate the implementation without semantic changes**

Move the implementation currently in `src/oda/service.py` to
`src/oda/application/service.py`. Change its relative imports from `.` to
`..` (for example `from ..errors import OdaError`). Replace the legacy module
with only:

```python
"""Compatibility imports for the legacy application-service path."""

from .application.service import OdaService, _action_key_params

__all__ = ["OdaService"]
```

Update internal production imports in API, CLI, tenant, and Demo modules to
`from .application.service import OdaService` (or `..application.service` in
the API package). Do not alter method signatures or emitted payloads.

- [ ] **Step 4: Run service, transport, and compatibility tests**

Run: `uv run pytest -q tests/test_module_compatibility.py tests/test_service.py tests/test_api.py tests/test_mcp.py tests/test_tenants.py`

Expected: PASS; the object identity test proves both import paths resolve to
the same class.

### Task 3: Extract exploration and readiness operations

**Files:**
- Create: `src/oda/application/exploration.py`
- Create: `src/oda/application/readiness.py`
- Modify: `src/oda/application/service.py`
- Modify: `tests/test_service.py`
- Modify: `tests/test_module_compatibility.py`

**Interfaces:**
- Consumes: `TBox`, `QueryExecutor`, SQLAlchemy engine, `OdaConfig`, and an
  `emit(kind, **payload)` callback supplied by `OdaService`.
- Produces: `ExplorationOperations` for sample/expand/property inspection and
  `readiness(tbox, engine)` for dependency checks.

- [ ] **Step 1: Write failing delegation and behavior tests**

```python
def test_service_delegates_sample_to_exploration_operations(service, monkeypatch):
    called = {}

    def sample(concept, limit=None):
        called.update(concept=concept, limit=limit)
        return {"items": [{"customer_id": 1}]}

    monkeypatch.setattr(service._exploration, "sample", sample)
    assert service.sample("Customer", "1")["items"] == [{"customer_id": 1}]
    assert called == {"concept": "Customer", "limit": "1"}


def test_readiness_module_keeps_current_response_shape(service):
    assert set(service.readiness()) == {"ok", "checks"}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -q tests/test_service.py -k 'delegates_sample or readiness_module'`

Expected: failure because `OdaService` has no `_exploration` delegate.

- [ ] **Step 3: Implement explicit operation objects**

Implement `ExplorationOperations` with this constructor:

```python
class ExplorationOperations:
    def __init__(self, tbox, engine, executor, config, emit): ...

    def sample(self, concept: str, limit: int | str | None = None) -> dict: ...
    def property_lookup(self, property: str) -> dict: ...
    def list_concepts(self, domain: str | None = None) -> dict: ...
    def column_stats(self, concept: str, property: str | None = None) -> dict: ...
    def property_values(self, concept: str, property: str | None = None,
                        limit: int | str | None = None) -> dict: ...
    def expand(self, concept: str) -> dict: ...
```

Move the corresponding implementation and private helpers
`_values_for_path`, `_incoming_links`, and `_count_concept` from
`OdaService`. Keep error codes and trace payloads byte-for-byte equivalent.
Move the existing readiness body to:

```python
def readiness(tbox, engine) -> dict: ...
```

Use `OdaService._emit` as the operations' emitter. Instantiate
`self._exploration` in `OdaService.__init__`; expose its methods through
thin delegates and make `OdaService.readiness()` call the new function.

- [ ] **Step 4: Run focused coverage**

Run: `uv run pytest -q tests/test_service.py tests/test_api.py tests/test_mcp.py`

Expected: PASS, including existing sample limit coercion and exploration-tool
tests.

### Task 4: Extract planning, verification, actions, and feedback operations

**Files:**
- Create: `src/oda/application/planning.py`
- Create: `src/oda/application/actions.py`
- Create: `src/oda/application/feedback.py`
- Modify: `src/oda/application/service.py`
- Modify: `tests/test_plan.py`
- Modify: `tests/test_actions.py`
- Modify: `tests/test_feedback.py`
- Modify: `tests/test_service.py`

**Interfaces:**
- Consumes: the stable `OdaService.query`, `OdaService.recall`, and
  `OdaService.relate` callbacks; engine, tenant, config, action settings,
  and emitter where needed.
- Produces: `QueryPlanner`, `ActionOperations`, and `FeedbackOperations`
  owned by the facade.

- [ ] **Step 1: Write failing facade-delegation tests**

```python
def test_service_delegates_plan_query(service, monkeypatch):
    monkeypatch.setattr(
        service._planner, "plan", lambda intent, hints=None: {"candidates": []}
    )
    assert service.plan_query("count customers") == {"candidates": []}


def test_service_delegates_feedback_report(service, monkeypatch):
    monkeypatch.setattr(service._feedback, "report", lambda minimum=None: {"suggestions": []})
    assert service.feedback_report() == {"suggestions": []}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest -q tests/test_plan.py tests/test_feedback.py -k delegates`

Expected: failure because the operation delegates do not exist.

- [ ] **Step 3: Implement the operation boundaries**

Implement `QueryPlanner(tbox, recall, relate, emit)` with `plan(intent,
hints)` and move `plan_query`, `_compile_query_workflow`, and
`_finalize_candidate` into it. Keep the facade's public `plan_query` method
as `return self._planner.plan(intent, hints)`.

Move claim verification into the same module as a function taking a query
callback:

```python
def verify(query_fn, query: dict, claims: list[dict], emit) -> dict: ...
```

Implement `ActionOperations(engine, tbox, tenant, allow_write_actions,
http_client, http_secrets, init_lock, emit)` and move action-table setup,
approval APIs, SQL/HTTP execution, dry run, and request-body rendering into
it. Preserve the `actions.py` persistence helpers as their own lower-level
module.

Implement `FeedbackOperations(engine, tenant, snapshot_hash, config)` and
move recall/question/error feedback methods into it. Keep `domains()` and
the compact `recall`/`query` façade methods in `OdaService` for this phase.

- [ ] **Step 4: Run focused action, plan, and feedback coverage**

Run: `uv run pytest -q tests/test_plan.py tests/test_actions.py tests/test_feedback.py tests/test_service.py`

Expected: PASS with no changed tool response shape or approval behavior.

### Task 5: Split the reference Agent into focused modules

**Files:**
- Create: `src/oda/agent/prompts.py`
- Create: `src/oda/agent/chat.py`
- Create: `src/oda/agent/trace.py`
- Create: `src/oda/agent/tool_runner.py`
- Create: `src/oda/agent/conversation.py`
- Modify: `src/oda/agent/__init__.py`
- Modify: `src/oda/demo.py`
- Modify: `src/oda/web.py`
- Modify: `src/oda/cli.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_web.py`
- Modify: `tests/test_verbose.py`
- Modify: `tests/test_module_compatibility.py`

**Interfaces:**
- Consumes: `application.service.OdaService`, `AgentConfig`, generated
  `demo_tool_specs`, and `self_check.check_answer`.
- Produces: stable public Agent classes in `oda.agent`; legacy `oda.demo`
  re-exports every existing public and test-used helper.

- [ ] **Step 1: Write failing new-path and legacy-identity tests**

```python
def test_agent_exports_match_legacy_demo_exports():
    from oda.agent import ChatClient, Conversation, DemoAgent, TracePrinter
    from oda.demo import ChatClient as LegacyChatClient
    from oda.demo import Conversation as LegacyConversation
    from oda.demo import DemoAgent as LegacyDemoAgent
    from oda.demo import TracePrinter as LegacyTracePrinter

    assert (ChatClient, Conversation, DemoAgent, TracePrinter) == (
        LegacyChatClient, LegacyConversation, LegacyDemoAgent, LegacyTracePrinter
    )
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest -q tests/test_module_compatibility.py -k agent_exports`

Expected: failure because the Agent exports do not yet exist.

- [ ] **Step 3: Move Agent responsibilities without changing behavior**

Move `SYSTEM_PROMPT`, `WIND_DOWN_PROMPT`, and `TOOL_SPECS` to `prompts.py`.
Move `ChatResult` and `ChatClient` to `chat.py`. Move `_trace_json_value`,
`_trace_messages`, and `TracePrinter` to `trace.py`.

Move `_run_tool`, `_run_traced_tool`, `_execute_query_workflow`, and
`_complete_turn` to `tool_runner.py`. Its public entry point remains:

```python
def complete_turn(service, chat, messages, max_turns, trace=None,
                  outcome=None, attempts=None, max_parallel_tools=None) -> str: ...
```

Move `DemoAgent`, `Conversation`, `_last_query_items`, and
`_last_grounding` to `conversation.py`. Create `agent/__init__.py` with the
four supported public classes and prompt/tool-spec constants. Replace
`oda.demo` with compatibility re-exports, including `_run_tool` and
`_execute_query_workflow` until test consumers are migrated deliberately.

Change Web and CLI imports to `oda.agent`, leaving only compatibility tests
on `oda.demo`.

- [ ] **Step 4: Run Agent, Web, CLI-trace, and contract tests**

Run: `uv run pytest -q tests/test_demo_agent.py tests/test_web.py tests/test_verbose.py tests/test_tool_contracts.py tests/test_consistency.py tests/test_module_compatibility.py`

Expected: PASS; `TOOL_SPECS` remains generated from the same contract source.

### Task 6: Document the new internal paths and complete the phase gate

**Files:**
- Modify: `README.md`
- Modify: `docs/CAPABILITIES.md`
- Modify: `docs/CAPABILITIES.zh-CN.md`
- Modify: `docs/SPEC.md`
- Modify: `docs/superpowers/specs/2026-08-24-architecture-modularization-design.md`
- Modify: `tests/test_module_compatibility.py`

**Interfaces:**
- Consumes: the compatibility façades and extracted modules from Tasks 2-5.
- Produces: documentation that names the canonical new internal paths while
  explicitly documenting legacy import compatibility.

- [ ] **Step 1: Write failing source-boundary tests**

```python
def test_legacy_modules_are_small_compatibility_facades():
    assert Path("src/oda/service.py").read_text(encoding="utf-8").count("\n") < 20
    assert Path("src/oda/demo.py").read_text(encoding="utf-8").count("\n") < 40


def test_new_internal_modules_do_not_import_legacy_facades():
    for path in Path("src/oda/application").glob("*.py"):
        assert "from ..service import" not in path.read_text(encoding="utf-8")
    for path in Path("src/oda/agent").glob("*.py"):
        assert "from ..demo import" not in path.read_text(encoding="utf-8")
```

- [ ] **Step 2: Run the tests to verify they fail or expose remaining legacy imports**

Run: `uv run pytest -q tests/test_module_compatibility.py -k 'legacy_modules or new_internal_modules'`

Expected: failure until façade modules are minimal and all internal imports
point to the new packages.

- [ ] **Step 3: Finish documentation and boundary cleanup**

Document `oda.application.service.OdaService` and `oda.agent` as the
canonical internal extension points. State that `oda.service` and `oda.demo`
remain supported compatibility modules for one release cycle. Do not change
MCP, REST, CLI, or Web user instructions.

- [ ] **Step 4: Run the complete acceptance gate**

Run:

```bash
uv run pytest -q
uv run oda docs check
python -m compileall -q src
git diff --check
rg -n '^(<<<<<<<|=======|>>>>>>>)' src tests docs README.md
```

Expected: all tests pass, generated tool contracts are current, compilation
and diff checks pass, and the conflict-marker search has no matches.

## Plan Self-Review

- Spec coverage: Tasks 1-4 implement the application boundary; Task 5
  implements the reference Agent boundary; Task 6 enforces compatibility and
  validates all external contracts. Transport/runtime migration is explicitly
  excluded from this phase as required by the design.
- Placeholder scan: no placeholder marker or undefined implementation step remains.
- Type consistency: operation objects receive dependencies explicitly;
  `OdaService` owns and delegates to them; Agent modules consume only the
  application service public API.
