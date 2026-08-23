# Agent-facing tool contract synchronization implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the 13 agent-facing ODA tool contracts a single code-defined source that deterministically produces the reference documentation, machine-readable contract, and Demo Agent tool schemas.

**Architecture:** An immutable `ToolContract` registry references the REST Pydantic request models and carries the agent-facing semantic copy. Pure render functions generate Markdown, JSON, and OpenAI-compatible function specifications. REST and MCP handlers retain their current registration and dispatch code; contract tests compare those registrations with the registry instead of generating them.

**Tech Stack:** Python 3.12, Pydantic v2, FastAPI, FastMCP, argparse, PyYAML, pytest, GitHub Actions.

**Spec:** `docs/superpowers/specs/2026-08-23-agent-tool-contract-sync-design.md`

## Global constraints

- The source registry covers exactly the 13 ontology tools, not `/feedback/recall`, `/health`, `/ready`, or `/metrics`.
- Generated artifacts are deterministic: registry order, UTF-8, two-space JSON indent, trailing newline, and no timestamps.
- The generator performs no database, T-Box, provider, network, or server operation.
- Generated contracts and metric-free documentation contain no API key, tenant, SQL, A-Box DSN, T-Box values, or result data.
- Do not change REST/MCP/Demo dispatch behavior or introduce complete result JSON Schema.
- Do not add a runtime dependency or create commits unless the user explicitly requests one.

---

## File structure

- Create `src/oda/api/contracts.py`: `ToolContract`, canonical ordered registry, model-to-JSON-schema conversion, deterministic Markdown/JSON renderers, artifact paths, sync/check functions, and Demo `TOOL_SPECS` builder.
- Modify `src/oda/api/app.py`: preserve/export REST request Pydantic models and type the existing `query` payloads as the already-supported `Query` DSL model before passing their dumped dictionaries to service methods.
- Modify `src/oda/demo.py`: replace the hand-written `TOOL_SPECS` literal with `demo_tool_specs()` from the registry; retain `_run_tool` dispatch unchanged.
- Modify `src/oda/cli.py`: add `docs sync` and `docs check` argparse commands calling the pure contract helpers.
- Modify `.github/workflows/ci.yml`: run `uv run --locked oda docs check` before seeding/running database tests.
- Replace `docs/TOOLS.md` and create `docs/generated/tool-contracts.json` through `oda docs sync` only.
- Create `tests/test_tool_contracts.py`: registry, rendering, REST/MCP/Demo consistency, and stale-artifact tests.
- Modify `tests/test_demo_agent.py` and `tests/test_consistency.py`: assert Demo schemas derive from the canonical registry while existing execution behavior remains covered.
- Modify `tests/test_ci_contract.py`: assert CI invokes `oda docs check`.

### Task 1: Define and validate the canonical tool-contract registry

**Files:**
- Create: `src/oda/api/contracts.py`
- Create: `tests/test_tool_contracts.py`
- Modify: `src/oda/api/app.py`

**Interfaces:**
- Produces `ToolContract` as a frozen dataclass with `name`, `summary`,
  `when_to_use`, `input_model`, `output_description`, `error_codes`,
  `rest_path`, `mcp_exposed`, and `demo_exposed`.
- Produces `TOOL_CONTRACTS: tuple[ToolContract, ...]` in canonical order.
- Produces `contract_input_schema(contract: ToolContract) -> dict` and
  `validate_contracts(contracts: Sequence[ToolContract]) -> None`.

- [ ] **Step 1: Write failing registry tests**

```python
def test_registry_has_the_canonical_13_tools_and_complete_agent_metadata() -> None:
    names = [contract.name for contract in TOOL_CONTRACTS]
    assert names == [
        "recall_ontology", "expand", "query_ontology", "invoke_action",
        "ontology_domains", "relate", "property_values", "sample",
        "plan_query", "verify", "property_lookup", "list_concepts", "column_stats",
    ]
    for contract in TOOL_CONTRACTS:
        assert contract.rest_path == f"/tools/{contract.name}"
        assert contract.summary and contract.when_to_use and contract.output_description
        assert contract.error_codes and contract.mcp_exposed and contract.demo_exposed

def test_contract_input_schema_comes_from_the_rest_request_model() -> None:
    recall = next(c for c in TOOL_CONTRACTS if c.name == "recall_ontology")
    schema = contract_input_schema(recall)
    assert schema["required"] == ["query"]
    assert schema["properties"]["top_k"]["anyOf"][0]["type"] == "integer"
```

- [ ] **Step 2: Run the registry tests and confirm they fail**

Run: `uv run pytest -q tests/test_tool_contracts.py`

Expected: import failure because the contracts module and public registry do not exist.

- [ ] **Step 3: Implement the frozen registry and pure schema helpers**

```python
@dataclass(frozen=True)
class ToolContract:
    name: str
    summary: str
    when_to_use: str
    input_model: type[BaseModel] | None
    output_description: str
    error_codes: tuple[str, ...]
    rest_path: str
    mcp_exposed: bool = True
    demo_exposed: bool = True

def contract_input_schema(contract: ToolContract) -> dict[str, Any]:
    if contract.input_model is None:
        return {"type": "object", "properties": {}, "required": []}
    return _normalize_schema(contract.input_model.model_json_schema())
```

Populate all 13 contracts with the existing agent-facing descriptions and
expected envelope error codes. Import the existing Pydantic request classes
from `oda.api.app`; `app.py` must not import `contracts.py`, so this does not
create a circular import. Change `QueryRequest.query` and `VerifyRequest.query`
from `dict` to the already-supported `Query` model, then call
`req.query.model_dump(by_alias=True)` in their handlers before calling service
methods. This gives REST, generated artifacts, and Demo the same exact DSL
schema without changing service-method inputs or envelope semantics.

- [ ] **Step 4: Run the registry tests and confirm they pass**

Run: `uv run pytest -q tests/test_tool_contracts.py`

Expected: PASS with a deterministic canonical sequence and Pydantic-derived
input schemas.

### Task 2: Render deterministic public artifacts and use the registry in Demo

**Files:**
- Modify: `src/oda/api/contracts.py`
- Modify: `src/oda/demo.py`
- Modify: `tests/test_tool_contracts.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_consistency.py`

**Interfaces:**
- Produces `render_tools_markdown(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> str`.
- Produces `render_tool_contracts_json(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> str`.
- Produces `demo_tool_specs(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> list[dict]`.
- `oda.demo.TOOL_SPECS` remains an import-compatible list equal to `demo_tool_specs()`.

- [ ] **Step 1: Write failing renderer and Demo consistency tests**

```python
def test_rendered_contract_artifacts_are_deterministic_and_safe() -> None:
    markdown = render_tools_markdown()
    encoded = render_tool_contracts_json()
    payload = json.loads(encoded)
    assert markdown.startswith("# ODA agent tool reference")
    assert encoded == render_tool_contracts_json()
    assert payload["version"] == 1
    assert [item["name"] for item in payload["tools"]] == [c.name for c in TOOL_CONTRACTS]
    assert "postgresql" not in encoded.lower()

def test_demo_tool_specs_are_derived_from_every_demo_contract() -> None:
    assert TOOL_SPECS == demo_tool_specs()
    assert [item["function"]["name"] for item in TOOL_SPECS] == [
        c.name for c in TOOL_CONTRACTS if c.demo_exposed
    ]
```

- [ ] **Step 2: Run renderer and Demo tests and confirm they fail**

Run: `uv run pytest -q tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_consistency.py`

Expected: renderer/helper imports fail and the Demo still owns a hand-written
`TOOL_SPECS` literal.

- [ ] **Step 3: Implement deterministic renderers and replace the Demo literal**

```python
def demo_tool_specs(contracts: Sequence[ToolContract] = TOOL_CONTRACTS) -> list[dict]:
    return [
        {
            "type": "function",
            "function": {
                "name": contract.name,
                "description": f"{contract.summary} {contract.when_to_use}",
                "parameters": contract_input_schema(contract),
            },
        }
        for contract in contracts if contract.demo_exposed
    ]
```

Render Markdown tables for name/purpose/when-to-use, input fields, output
semantics, errors, and transport availability. Render JSON with a top-level
`{"version": 1, "tools": [...]}` envelope. Use `json.dumps(..., indent=2,
ensure_ascii=False) + "\n"`. In `demo.py`, delete only the duplicate schema
constants/list and import `TOOL_SPECS` from the contracts module; preserve
`SYSTEM_PROMPT`, `ChatClient`, and `_run_tool` exactly.

- [ ] **Step 4: Run renderer and Demo tests and confirm they pass**

Run: `uv run pytest -q tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_consistency.py`

Expected: PASS; the existing mocked agent loops keep their behavior and all
Demo tool schemas equal the registry-derived schemas.

### Task 3: Add sync/check commands and tracked generated artifacts

**Files:**
- Modify: `src/oda/api/contracts.py`
- Modify: `src/oda/cli.py`
- Replace: `docs/TOOLS.md`
- Create: `docs/generated/tool-contracts.json`
- Modify: `tests/test_tool_contracts.py`

**Interfaces:**
- Produces `ARTIFACTS: dict[Path, Callable[[], str]]` rooted at repository cwd.
- Produces `sync_artifacts(root: Path = Path.cwd()) -> list[Path]`.
- Produces `check_artifacts(root: Path = Path.cwd()) -> list[Path]`, returning
  stale/missing paths without modifying them.
- Produces `oda docs sync` exit 0 and `oda docs check` exit 0 when current,
  exit 1 when stale.

- [ ] **Step 1: Write failing CLI and stale-artifact tests**

```python
def test_docs_sync_then_check_generates_both_contract_artifacts(tmp_path, capsys) -> None:
    assert main(["docs", "sync", "--root", str(tmp_path)]) == 0
    assert (tmp_path / "docs/TOOLS.md").exists()
    assert (tmp_path / "docs/generated/tool-contracts.json").exists()
    assert main(["docs", "check", "--root", str(tmp_path)]) == 0

def test_docs_check_reports_a_manually_stale_artifact(tmp_path, capsys) -> None:
    sync_artifacts(tmp_path)
    (tmp_path / "docs/TOOLS.md").write_text("manual edit\n", encoding="utf-8")
    assert main(["docs", "check", "--root", str(tmp_path)]) == 1
    assert "docs/TOOLS.md" in capsys.readouterr().err
```

- [ ] **Step 2: Run CLI tests and confirm they fail**

Run: `uv run pytest -q tests/test_tool_contracts.py`

Expected: argparse rejects the unknown `docs` command and artifact helper
functions are absent.

- [ ] **Step 3: Implement pure artifact synchronization and the CLI group**

```python
docs = sub.add_parser("docs", help="generate or check agent-facing tool contracts")
docs_sub = docs.add_subparsers(dest="docs_command", required=True)
for command in ("sync", "check"):
    child = docs_sub.add_parser(command)
    child.add_argument("--root", type=Path, default=Path.cwd())
```

`sync` writes only the two declared artifacts, creating `docs/generated` as
needed, and prints each repository-relative path. `check` compares bytes,
prints every stale/missing repository-relative path to stderr, and returns 1
without writes. Run `uv run oda docs sync` once to replace the tracked
`docs/TOOLS.md` and create `docs/generated/tool-contracts.json`.

- [ ] **Step 4: Run CLI/artifact tests and direct command verification**

Run: `uv run pytest -q tests/test_tool_contracts.py && uv run oda docs check`

Expected: PASS; the tracked Markdown and JSON match the renderer exactly.

### Task 4: Enforce REST/MCP consistency and make CI reject stale contracts

**Files:**
- Modify: `tests/test_tool_contracts.py`
- Modify: `tests/test_ci_contract.py`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces tests that compare `TOOL_CONTRACTS` with FastAPI `/tools/*` route
  names/body models and FastMCP `list_tools()` names.
- CI invokes `uv run --locked oda docs check` before database seed/test steps.

- [ ] **Step 1: Write failing transport and CI contract tests**

```python
def test_registry_matches_rest_routes_and_their_body_models() -> None:
    app = create_app(TenantRegistry())
    routes = {route.path: route for route in app.routes if route.path.startswith("/tools/")}
    assert set(routes) == {contract.rest_path for contract in TOOL_CONTRACTS}
    for contract in TOOL_CONTRACTS:
        expected = contract.input_model
        actual = routes[contract.rest_path].dependant.body_params
        assert (actual[0].type_ if actual else None) is expected

def test_ci_checks_generated_tool_contracts_before_database_tests() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "uv run --locked oda docs check" in workflow
    assert workflow.index("oda docs check") < workflow.index("Seed Chinook")
```

- [ ] **Step 2: Run transport and CI tests and confirm they fail**

Run: `uv run pytest -q tests/test_tool_contracts.py tests/test_ci_contract.py`

Expected: CI lacks the docs-check step; REST/MCP consistency assertions expose
any difference between the new registry and existing registrations.

- [ ] **Step 3: Add the CI gate and correct every registry mismatch**

Insert a dedicated `Check generated agent tool contracts` step after locked
dependency installation and before `Seed Chinook and enable pgvector`. Use
`uv run --locked oda docs check`. Ensure the registry's `input_model` values
match the exact FastAPI request types and `mcp_exposed` names match
`asyncio.run(create_mcp(None).list_tools())`; listing tools must not invoke a
service method.

- [ ] **Step 4: Run focused checks, complete database regression, and syntax verification**

Run: `uv run pytest -q tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_consistency.py tests/test_ci_contract.py && uv run oda docs check && ODA_REQUIRE_TEST_DB=1 uv run pytest -q && uv run python -m compileall -q src && git diff --check`

Expected: all consistency/CLI tests and the full required database suite pass;
generated artifacts are current and no whitespace errors exist.
