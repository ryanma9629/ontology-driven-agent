# Semantic Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Reduce T-Box Rules to retrievable business definitions that guide an Agent's normal A-Box DSL planning, and remove the experimental Rule execution engine.

**Architecture:** Rules remain a T-Box v3 primitive and an ontology concept kind (`rule`). A rule is recalled and expanded with the related business question, then its name, purpose, and definition are provided to the Agent as planning context. The only data-execution path remains `plan_abox_query` / `query_abox` and the selected A-Box backend adapter; no Rule compiles to a separate query plan or returns deterministic matches.

**Tech Stack:** Python 3.12, Pydantic v2, FastAPI, FastMCP, pytest, YAML T-Box files.

**Spec:** User-approved in-thread design: Rules are semantic definitions, not an independently executable rule engine.

## Global Constraints

- Keep `rules` as a top-level T-Box v3 feature; T-Box v1/v2 must continue to reject top-level Rules.
- The minimum authoring surface is `name` and `definition`; `code`, `purpose`, `aliases`, and `domains` are optional metadata.
- Do not add a new Rule query language, an implicit Rule-to-DSL compiler, keyword routing, or LLM calls in the service layer.
- A recalled Rule is context, not evidence that a customer or other subject satisfies the Rule.
- This is an intentional breaking removal of the experimental `evaluate_rule` REST/MCP/Demo tool. Do not retain compatibility shims.
- Preserve the existing normal envelope, readiness, and A-Box query behavior except for removal of Rule-execution-specific fields.

---

## Target T-Box shape

```yaml
version: 3

rules:
  frequent_large_external_transfer:
    code: R003
    name: "频繁大额外部转出识别"
    purpose: "识别短期内多次大额向外转出的资金异动模式。"
    definition: >
      7天内外部转出笔数>=3，且其中单笔>=5万元的交易笔数>=2，
      且外部转出合计>=10万元。
    aliases: [频繁大额转出, short-term large external transfer]
    domains: [transaction, customer]
```

The YAML mapping key is the stable snake_case canonical identifier. `name` is the human-facing business concept. `definition` is the authoritative criterion. The service does not parse the definition as executable logic.

## File and module changes

| Area | Change |
| --- | --- |
| `src/oda/tbox/rules.py` | Replace execution-oriented Pydantic models with one minimal `RuleDef`. |
| `src/oda/rules/registry.py` | Retain name/code resolution and metadata validation only; remove dependency-plan and template traversal logic. |
| `src/oda/rules/introspection.py`, `src/oda/context/recall/index.py` | Keep Rule discovery; return semantic metadata only. |
| `src/oda/context/relate.py`, `src/oda/abox/exploration.py`, `src/oda/tbox/lint.py` | Remove execution-derived Rule edges, property usage inspection, and implementation lint checks. |
| `src/oda/application/service.py`, `readiness.py`, `runtime/config.py`, `runtime/tenants.py` | Remove evaluator construction, configuration, readiness state, tenant aggregation, and service method. |
| `src/oda/transport/rest/*`, `mcp.py`, `agent/*` | Remove `evaluate_rule` transport, dispatch, contracts, prompt instructions, and Rule execution traces. |
| `src/oda/transport/web/*` | Render Rules as definitions; remove evaluable/backend/implementation badges and counts. |
| `src/oda/rules/{compiler,evaluator,plan,results,templates}.py` | Delete. |
| `src/oda/abox/backends/{base.py,relational/rule_compiler.py}` | Delete the Rule plan optimizer protocol and relational implementation. |
| Rule evaluator/optimizer tests | Delete; replace only schema/discovery/contract regression coverage. |
| User documentation and generated tool contracts | Rewrite and regenerate to remove Rule execution claims. |

## Task 1: Write the minimal semantic Rule schema

**Files:**
- Modify: `src/oda/tbox/rules.py`
- Modify: `src/oda/tbox/model.py`
- Modify: `src/oda/tbox/loader.py`
- Modify: `src/oda/tbox/lint.py`
- Modify: `src/oda/context/relate.py`
- Modify: `src/oda/abox/exploration.py`
- Test: `tests/test_tbox_rules.py`, `tests/test_tbox_lint.py`, `tests/test_relate.py`, `tests/test_exploration.py`

**Interfaces:**
- Produces `RuleDef` with `code`, `name`, `purpose`, `definition`, `aliases`, and `domains`.
- `TBox.rules` remains `dict[str, RuleDef]` and remains legal only when `version == 3`.

- [ ] **Step 1: Write failing schema tests**

```python
def test_v3_rule_accepts_minimal_business_definition() -> None:
    tbox = parse_tbox({
        "version": 3,
        "object_types": {},
        "rules": {
            "large_outflow": {
                "name": "Large external outflow",
                "definition": "An external transfer is at least CNY 50,000.",
            }
        },
    })
    assert tbox.rules["large_outflow"].name == "Large external outflow"


def test_v3_rule_rejects_execution_schema() -> None:
    with pytest.raises(TBoxError, match="implementation.*Extra inputs"):
        parse_tbox({
            "version": 3,
            "object_types": {},
            "rules": {
                "large_outflow": {
                    "name": "Large external outflow",
                    "definition": "...",
                    "implementation": {"query": {"select": "Transaction"}},
                }
            },
        })
```

- [ ] **Step 2: Run the focused schema tests and confirm they fail because the old schema requires execution-era fields.**

Run: `uv run pytest tests/test_tbox.py -q`

- [ ] **Step 3: Replace execution models with the minimal `RuleDef`.**

```python
class RuleDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = None
    name: str
    purpose: str | None = None
    definition: str
    aliases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
```

Keep only code uniqueness and declared-domain validation in the loader/registry. Remove checks for subjects, object dependencies, template references, execution workflows, and evaluator compilation.

Change `find_entity_paths` back to a pure Object Type/link graph: Rules have no structural relation edge once `subject` and `uses` are removed, so a Rule supplied as either endpoint must return `validation_error` explaining that path discovery supports Object Types only. Remove the execution-derived `used_by_rules` field from `find_properties`. Remove Rule implementation/dependency lint findings; do not warn when a minimal Rule has no aliases.

- [ ] **Step 4: Run focused T-Box tests and then `uv run oda validate examples/zyb_marketing/tbox.yaml`.**

- [ ] **Step 5: Commit only the schema and schema-test changes.**

Suggested message: `refactor: simplify semantic rule schema`

## Task 2: Keep Rule retrieval and expansion, but make the context semantic-only

**Files:**
- Modify: `src/oda/rules/registry.py`
- Modify: `src/oda/rules/introspection.py`
- Modify: `src/oda/context/recall/index.py`
- Modify: `src/oda/application/service.py`
- Test: `tests/test_recall.py`, `tests/test_service.py`

**Interfaces:**
- `RuleRegistry.resolve(name_or_code)` remains available for `get_ontology_entity(..., kind="rule")`.
- Rule recall cards expose `kind`, canonical name, code, display name, description/definition summary, and domains.
- Expanded Rule payload contains only semantic fields; it contains no implementation or backend availability state.

- [ ] **Step 1: Write failing discovery tests.**

```python
def test_rule_recall_card_is_semantic_context(tbox) -> None:
    card = RecallIndex(tbox).recall("large outflow", kinds=["rule"])["cards"][0]
    assert card["kind"] == "rule"
    assert card["payload"]["name"] == "Large external outflow"
    assert "evaluable" not in card["payload"]


def test_expand_rule_returns_definition_without_execution_state(service) -> None:
    rule = service.get_ontology_entity("large_outflow", kind="rule")["concept"]
    assert rule["definition"] == "An external transfer is at least CNY 50,000."
    assert "implementation" not in rule
    assert "backend_available" not in rule
```

- [ ] **Step 2: Run these tests and confirm they fail because the current payload exposes `statement`, `outcome`, and evaluability fields.**

- [ ] **Step 3: Simplify registry and introspection output.**

Map `name`/`purpose`/`definition` directly into expansion. Embed the same fields in recall text so semantic retrieval continues to work. Keep code-based lookup, because `R003` is useful in business material, but do not add any executable dependency graph.

- [ ] **Step 4: Update the Demo Agent prompt.**

Replace Rule evaluation instructions with explicit evidence grounding:

```text
When a relevant Rule is recalled, expand it and use its definition as business context.
Use normal A-Box queries to test the definition's conditions. A recalled Rule is not a
data match; claim that a subject satisfies it only when returned query evidence covers
the required conditions.
```

- [ ] **Step 5: Run the recall, service, and demo-agent focused tests.**

- [ ] **Step 6: Commit the discovery/context changes.**

Suggested message: `refactor: expose rules as semantic context`

## Task 3: Remove the executable Rule engine and public tool

**Files:**
- Delete: `src/oda/rules/compiler.py`
- Delete: `src/oda/rules/evaluator.py`
- Delete: `src/oda/rules/plan.py`
- Delete: `src/oda/rules/results.py`
- Delete: `src/oda/rules/templates.py`
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/application/readiness.py`
- Modify: `src/oda/runtime/config.py`
- Modify: `src/oda/abox/backends/base.py`
- Delete: `src/oda/abox/backends/relational/rule_compiler.py`
- Modify: `src/oda/transport/rest/app.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `src/oda/transport/mcp.py`
- Modify: `src/oda/agent/tool_runner.py`
- Modify: `src/oda/agent/trace.py`
- Modify: `src/oda/errors.py`
- Modify: `src/oda/runtime/tenants.py`
- Modify: `src/oda/context/relate.py`
- Modify: `src/oda/abox/exploration.py`
- Test: `tests/test_api.py`, `tests/test_mcp.py`, `tests/test_tool_contracts.py`, `tests/test_cli.py`, `tests/test_admission.py`, `tests/test_tool_arguments.py`, `tests/test_metrics.py`, `tests/test_demo_agent.py`, `tests/test_demo_trace_report.py`, `tests/test_readiness.py`
- Delete: `tests/test_rule_compiler.py`, `tests/test_rule_evaluator.py`, `tests/test_relational_rule_compiler.py`, and evaluator-specific assertions embedded in broader tests.

**Interfaces:**
- `OdaService.evaluate_rule` no longer exists.
- `/tools/evaluate_rule` and MCP `evaluate_rule` no longer exist.
- The canonical tool registry excludes `evaluate_rule`.
- `readiness()` reports only service/backend readiness, not Rule executor availability.

- [ ] **Step 1: Write failing public-contract tests.**

```python
def test_rule_evaluation_is_not_a_public_tool() -> None:
    names = {tool.name for tool in TOOL_CONTRACTS}
    assert "evaluate_rule" not in names


def test_mcp_toolset_has_no_rule_executor(service) -> None:
    names = _tool_names(create_mcp(service))
    assert "evaluate_rule" not in names
```

- [ ] **Step 2: Run the focused contract tests and confirm they fail because `evaluate_rule` is still registered.**

- [ ] **Step 3: Delete the public transport and service path.**

Remove the request model, REST endpoint, MCP function, Demo dispatcher branch, admission name, error repair hints, metrics, traces, configuration, readiness counters, tenant rule aggregation, and Rule optimizer integration. Do not leave a deprecated endpoint or a method that returns a migration error.

- [ ] **Step 4: Delete execution-only modules and tests.**

Remove imports before deleting files. Search for `RuleEvaluator`, `RuleCompiler`, `RulePlanOptimizer`, `evaluate_rule`, `rule_evaluation`, `backend_available`, `evaluable`, and `implementation_present` until no product-code references remain.

- [ ] **Step 5: Run focused transport, contracts, and readiness tests.**

- [ ] **Step 6: Commit the executor removal.**

Suggested message: `refactor: remove experimental rule executor`

## Task 4: Present semantic Rules coherently in the web ontology viewer

**Files:**
- Modify: `src/oda/transport/web/app.py`
- Modify: `src/oda/transport/web/static/app.js`
- Modify: `src/oda/transport/web/static/style.css`
- Test: `tests/test_web.py`

**Interfaces:**
- `/ontology` reports `rule_count`, and each Rule includes canonical identifier, code, name, purpose, definition, aliases, and domains.
- The browser renders Rule definitions in the existing ontology modal.

- [ ] **Step 1: Write a failing endpoint test.**

```python
def test_ontology_payload_exposes_semantic_rule_only(client) -> None:
    rule = client.get("/ontology").json()["rules"][0]
    assert rule["name"] == "Large external outflow"
    assert rule["definition"]
    assert "state" not in rule
    assert "implementation" not in rule
```

- [ ] **Step 2: Run it and confirm it fails because the current payload uses semantic-only/evaluable state and implementation metadata.**

- [ ] **Step 3: Replace execution badges with a compact definition card.**

Use the existing modal and native disclosure UI. Show the name and code in the summary; show purpose, definition, aliases, and domains after expansion. Do not add a run button, backend badge, or implementation panel.

- [ ] **Step 4: Run web tests and manually open a v3 T-Box demo to confirm the modal remains readable.**

- [ ] **Step 5: Commit web-view changes.**

Suggested message: `refactor: present rules as ontology definitions`

## Task 5: Migrate authoring examples, documentation, and generated contracts

**Files:**
- Modify: `docs/AUTHORING_TBOX.md`
- Modify: `docs/TOOLS.md`
- Modify: `README.md`
- Modify: `CAPABILITIES.md`
- Modify: `docs/OPERATIONS.md`
- Modify: `docs/operations/metrics.md`
- Modify: `docs/operations/slo.md`
- Modify: `docs/generated/tool-contracts.json` via `uv run oda docs sync`
- Modify: `examples/chinook/tbox.yaml`
- Modify: `examples/zyb_marketing/tbox.yaml` only as needed to conform to the final semantic Rule schema
- Test: `tests/test_docs.py`, `tests/test_tool_contracts.py`

- [ ] **Step 1: Write failing documentation-contract assertions.**

```python
def test_published_contract_has_no_rule_executor() -> None:
    tools = json.loads(Path("docs/generated/tool-contracts.json").read_text())["tools"]
    assert "evaluate_rule" not in {tool["name"] for tool in tools}
```

- [ ] **Step 2: Rewrite authoring guidance.**

Document only the minimal Rule shape and the distinction between a recalled business definition and data evidence. Remove all Rule implementation/workflow/optimizer guidance. Keep the `[experimental]` label unless separately changed by product decision.

- [ ] **Step 3: Migrate checked-in and local example Rules.**

Convert Chinook's `HighValueInvoice` from its query implementation into a semantic definition. Convert each ZYB Rule by mapping spreadsheet fields as follows: `规则编号` → `code`, `规则名称` → `name`, `业务目标` → `purpose`, and `触发条件（可执行口径）` → `definition`. Preserve aliases/domains only when they are already useful discovery metadata; do not invent executable mappings from the spreadsheet's related-object columns.

- [ ] **Step 4: Remove Rule executor operations material.**

Delete Rule execution metrics, SLO references, readiness backend-availability counts, and API error documentation. Update tool counts wherever they are stated.

- [ ] **Step 5: Regenerate published contracts and run documentation tests.**

Run: `uv run oda docs sync && uv run pytest tests/test_docs.py tests/test_tool_contracts.py -q`

- [ ] **Step 6: Commit documentation and contract changes.**

Suggested message: `docs: describe rules as semantic ontology context`

## Task 6: Full verification and removal audit

**Files:**
- No new product files.

- [ ] **Step 1: Run static removal audit.**

Run:

```bash
rg -n "RuleEvaluator|RuleCompiler|RulePlanOptimizer|evaluate_rule|rule_evaluation|implementation_present|backend_available|evaluable" src tests docs README.md CAPABILITIES.md
```

Expected: no active product references. Historical plans under `docs/superpowers/plans/` may retain prior-design references and should be left intact as historical records.

- [ ] **Step 2: Validate representative T-Boxes.**

Run:

```bash
uv run oda validate examples/chinook/tbox.yaml
uv run oda validate examples/zyb_marketing/tbox.yaml
uv run oda tbox-lint examples/zyb_marketing/tbox.yaml
```

- [ ] **Step 3: Run the full test suite.**

Run: `uv run pytest -q`

Expected: zero failures.

- [ ] **Step 4: Check the worktree and diff quality.**

Run: `git diff --check && git status --short`

- [ ] **Step 5: Commit the final audit only if there are audit-only changes.**

Suggested message: `test: verify semantic rule migration`

## Acceptance criteria

1. A T-Box v3 Rule with only `name` and `definition` validates.
2. A Rule containing `implementation` fails schema validation.
3. A user question can recall and expand a Rule as context alongside Object Types.
4. The Agent prompt requires ordinary A-Box evidence before it declares a Rule satisfied.
5. No `evaluate_rule` tool, REST route, MCP method, Rule plan, optimizer, Rule executor metric, or Rule executor readiness state remains.
6. The ontology web modal displays Rules as definitions, without execution affordances.
7. Published documents and generated contracts match the public toolset.
8. The full test suite passes.
