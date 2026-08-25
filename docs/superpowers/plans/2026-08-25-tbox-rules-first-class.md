# First-class T-Box Rules Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add Rules as a first-class T-Box v3 primitive that agents can discover, inspect, relate, and deterministically evaluate through one new `evaluate_rule` tool.

**Architecture:** T-Box models own Rule semantics and static validation; `oda.rules` binds typed templates and compiles them into a backend-neutral `RulePlan`; a bounded fallback evaluator executes Query nodes through the existing service and performs subject-set composition without depending on PostgreSQL; transports expose one canonical contract while existing discovery tools become kind-aware. The relational adapter may optimize eligible plans, but fallback behavior remains the correctness reference.

**Tech Stack:** Python 3.12, Pydantic v2, SQLAlchemy 2, PostgreSQL/pgvector, FastAPI, FastMCP, vanilla JavaScript, pytest.

**Spec:** `docs/superpowers/specs/2026-08-25-tbox-rules-first-class-design.md`

## Global Constraints

- Preserve T-Box v1/v2 loading; only v3 may declare top-level `rules`.
- Keep Rule meaning separate from optional deterministic implementation.
- Reuse Query DSL; do not add SQL/Python/JavaScript expressions or a second condition DSL.
- Never use an LLM inside Rule validation, compilation, or evaluation.
- Never infer `not_matched` from absence unless `assessed_step` proves assessability.
- Fail with `rule_evaluation_incomplete` if an intermediate result cannot be exhausted without truncation.
- Treat constants as immutable and inputs as typed scalar values; bind only exact `{"$input": ...}` and `{"$constant": ...}` nodes.
- Keep the evaluator backend-neutral. Relational optimization must be optional and behaviorally equivalent to fallback execution.
- Use low-cardinality metric labels; Rule names appear only in structured traces/logs.
- Do not persist Rule Matches automatically.
- Use synthetic fixtures in tracked tests; do not depend on ignored banking examples.
- Preserve the user's unrelated `.github/workflows/ci.yml` working-tree change in every commit.

---

## Task 1: Add T-Box v3 Rule schema and semantic-only loading

**Files:**

- Create: `src/oda/tbox/rules.py`
- Modify: `src/oda/tbox/model.py`
- Modify: `src/oda/tbox/loader.py`
- Create: `tests/test_tbox_rules.py`
- Modify: `tests/test_tbox.py`

**Interfaces:**

```python
RuleKind = Literal["object_type", "rule"]
RuleSetOperator = Literal["all_of", "any_of", "exclude"]

class RuleConstantDef(BaseModel):
    type: ScalarType
    value: Any
    description: str
    values: list[str] | None = None

class RuleInputDef(BaseModel):
    type: ScalarType
    required: bool = True
    description: str
    values: list[str] | None = None

class RuleUsesDef(BaseModel):
    object_types: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)

class RuleOutcomeDef(BaseModel):
    name: str
    description: str

class RuleWorkflowScopeBinding(BaseModel):
    step: str
    subject_key: str
    to_filter: str

class RuleResultDef(BaseModel):
    subject_key: dict[str, str]
    scope_bindings: dict[str, str] | list[RuleWorkflowScopeBinding]

class RuleCombineDef(BaseModel):
    operator: RuleSetOperator
    inputs: list[str] = Field(min_length=2)

class RuleWorkflowStep(BaseModel):
    id: str
    query: dict[str, Any] | None = None
    rule: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    combine: RuleCombineDef | None = None

class RuleWorkflowDef(BaseModel):
    steps: list[RuleWorkflowStep] = Field(min_length=1)
    result_step: str
    assessed_step: str | None = None

class RuleImplementationDef(BaseModel):
    query: dict[str, Any] | None = None
    workflow: RuleWorkflowDef | None = None
    result: RuleResultDef

class RuleDef(BaseModel):
    code: str | None = None
    display_name: str
    description: str
    aliases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    subject: str
    statement: str
    uses: RuleUsesDef = Field(default_factory=RuleUsesDef)
    constants: dict[str, RuleConstantDef] = Field(default_factory=dict)
    inputs: dict[str, RuleInputDef] = Field(default_factory=dict)
    outcome: RuleOutcomeDef
    implementation: RuleImplementationDef | None = None
```

`TBox` becomes:

```python
class TBox(BaseModel):
    version: Literal[1, 2, 3] = 1
    domains: dict[str, str] = Field(default_factory=dict)
    object_types: dict[str, ObjectType]
    rules: dict[str, RuleDef] = Field(default_factory=dict)
```

- [ ] **Step 1: Write failing schema tests**

Cover these exact cases:

```python
def test_v3_loads_semantic_only_rule() -> None:
    tbox = parse_tbox(_v3_tbox(rule=_semantic_rule()))
    assert tbox.rules["DormantCustomer"].implementation is None
    assert tbox.rules["DormantCustomer"].subject == "Customer"

def test_v2_cannot_declare_rules() -> None:
    with pytest.raises(TBoxError, match="version 3"):
        parse_tbox({**_v2_tbox(), "rules": {"DormantCustomer": _semantic_rule()}})

def test_v3_keeps_v2_object_identity_requirements() -> None:
    raw = _v3_tbox(rule=_semantic_rule())
    raw["object_types"]["Customer"].pop("title")
    with pytest.raises(TBoxError, match="requires a title property"):
        parse_tbox(raw)

def test_rule_implementation_requires_exactly_one_query_or_workflow() -> None:
    # neither and both must be rejected
```

Also test PascalCase Rule names, snake_case input/constant/outcome names, enum value declarations, duplicate workflow step IDs, and typed constant literals for decimal/date/datetime/boolean/uuid.

- [ ] **Step 2: Confirm the tests fail before implementation**

Run: `uv run pytest tests/test_tbox_rules.py tests/test_tbox.py -q`

Expected: `RuleDef`/`TBox.rules` imports or v3 parsing fail.

- [ ] **Step 3: Implement strict Pydantic models**

Use `ConfigDict(extra="forbid")` on every Rule model. Reuse `ScalarType` from `model.py`. Validate constant values with `TypeAdapter` per scalar type and normalize JSON-safe values through `model_dump(mode="json")`. A workflow step must contain exactly one of `query`, `rule`, or `combine`; `inputs` is valid only on a Rule step. An implementation must contain exactly one of `query` or `workflow`.

In `TBox._check`, change v2-only Object Type checks from `version == 2` to `version >= 2`, and reject nonempty `rules` when `version < 3`.

- [ ] **Step 4: Keep strict validation compatible**

Change `_strict_errors()` to accept versions 2 and 3. Add strict description checks for Rule, outcome, input, and constant fields. Do not require `implementation`.

- [ ] **Step 5: Run schema regression tests**

Run: `uv run pytest tests/test_tbox.py tests/test_tbox_rules.py tests/test_config.py -q`

Expected: PASS; all existing v1/v2 fixtures still load.

- [ ] **Step 6: Commit the schema slice**

```bash
git add src/oda/tbox/model.py src/oda/tbox/rules.py src/oda/tbox/loader.py tests/test_tbox_rules.py tests/test_tbox.py
git commit -m "feat: add tbox v3 rule schema"
```

---

## Task 2: Validate Rule references, dependency graphs, and lint findings

**Files:**

- Create: `src/oda/rules/__init__.py`
- Create: `src/oda/rules/registry.py`
- Modify: `src/oda/tbox/model.py`
- Modify: `src/oda/tbox/loader.py`
- Modify: `src/oda/tbox/lint.py`
- Modify: `tests/test_tbox_rules.py`
- Modify: `tests/test_tbox_lint.py`

**Interfaces:**

```python
@dataclass(frozen=True)
class RuleReference:
    name: str
    rule: RuleDef

class RuleRegistry:
    def __init__(self, tbox: TBox) -> None: ...
    def resolve(self, name_or_code: str) -> RuleReference: ...
    def dependency_order(self, root: str, max_depth: int) -> list[str]: ...
    def used_by(self, rule_name: str) -> list[str]: ...

def validate_rule_references(tbox: TBox) -> list[str]: ...
def walk_rule_template(value: Any) -> Iterator[tuple[tuple[str, ...], Any]]: ...
```

- [ ] **Step 1: Write failing graph and lint tests**

Test unknown subject/domain/Object Type/Rule references, duplicate codes, self-cycle, multi-Rule cycle, unknown workflow inputs, missing `result_step`, missing `assessed_step`, unknown combine inputs, and a cycle formed only through combine steps.

Add lint assertions for these stable codes:

```python
assert {finding.code for finding in findings} >= {
    "rule_missing_aliases",
    "rule_declared_object_unused",
    "rule_declared_dependency_unused",
    "rule_implementation_dependency_undeclared",
    "rule_isolated",
}
```

- [ ] **Step 2: Confirm validation tests fail**

Run: `uv run pytest tests/test_tbox_rules.py tests/test_tbox_lint.py -q`

Expected: invalid Rule graphs currently load or lint emits no Rule findings.

- [ ] **Step 3: Implement canonical lookup and cycle detection**

Build immutable name/code indexes. `resolve()` accepts canonical Rule name or unique code and raises `OdaError("unknown_rule", ...)`. Use deterministic depth-first traversal with a visiting stack so cycle errors include the complete path, for example `A -> B -> C -> A`.

Static validation must ensure:

- all Rule domains, subjects, `uses.object_types`, and `uses.rules` exist;
- codes are unique;
- every workflow Rule step appears in `uses.rules`;
- every workflow query `select` appears in `uses.object_types`;
- workflow result/assessed/combine inputs exist and the workflow DAG is acyclic;
- subject keys declared by `result.subject_key` exactly cover the subject Object Type Key.

- [ ] **Step 4: Add deterministic lint only**

Use structural template traversal. Do not compare natural-language words. A Rule is isolated when it declares no Object Type or Rule dependencies and no other Rule depends on it. Lint remains non-blocking.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_tbox_rules.py tests/test_tbox_lint.py -q`

```bash
git add src/oda/rules src/oda/tbox/model.py src/oda/tbox/loader.py src/oda/tbox/lint.py tests/test_tbox_rules.py tests/test_tbox_lint.py
git commit -m "feat: validate rule dependencies and lint"
```

---

## Task 3: Index and recall heterogeneous Object Type and Rule cards

**Files:**

- Modify: `src/oda/context/recall/index.py`
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/transport/rest/app.py`
- Modify: `tests/test_recall.py`
- Modify: `tests/test_service.py`

**Interfaces:**

```python
OntologyKind = Literal["object_type", "rule"]

@dataclass(frozen=True)
class ConceptCard:
    kind: OntologyKind
    name: str
    domains: tuple[str, ...]
    description: str
    payload: dict[str, Any]
    score: float

def RecallIndex.recall(
    ...,
    kinds: Sequence[OntologyKind] | None = None,
) -> RecallResult: ...
```

`RecallRequest` and `OdaService.recall()` gain `kinds`. Existing calls without it search both kinds on v3 and only Object Types on v1/v2.

- [ ] **Step 1: Write failing recall tests**

Cover exact match by Rule canonical name, code, display name, and alias; semantic Rule recall; `kinds=["rule"]`; multi-domain Rule filtering; mixed token budget; and an Object Type/Rule name collision represented as two cards with distinct `kind`.

- [ ] **Step 2: Confirm tests fail**

Run: `uv run pytest tests/test_recall.py tests/test_service.py -q`

Expected: recall returns Object Type cards only and rejects `kinds`.

- [ ] **Step 3: Migrate the derived recall table safely**

The recreated table shape is:

```sql
CREATE TABLE oda.recall_index (
    snapshot_hash TEXT NOT NULL,
    kind          TEXT NOT NULL,
    entry_id      TEXT NOT NULL,
    domains       TEXT[] NOT NULL DEFAULT '{}',
    name          TEXT NOT NULL,
    tokens        TEXT[] NOT NULL DEFAULT '{}',
    embedding     vector(<dimension>) NOT NULL,
    PRIMARY KEY (snapshot_hash, kind, entry_id)
)
```

`ensure_schema()` checks both embedding dimension and presence/type of `kind`/`domains`; because this table is derived, drop and rebuild an old shape rather than writing an in-place data migration. Domain filtering uses `:domain = ANY(domains)`.

- [ ] **Step 4: Build mixed blobs and cards**

Rule embedding text includes name, code, display name, aliases, description, statement, outcome, subject, domains, and declared dependencies. Rule payload includes `code`, `display_name`, `subject`, `outcome`, and `evaluable`; Object Type payload keeps `domain`, `properties`, `links`, and `actions`. Every serialized card includes `kind`.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_recall.py tests/test_service.py tests/test_api.py -q`

```bash
git add src/oda/context/recall/index.py src/oda/application/service.py src/oda/transport/rest/app.py tests/test_recall.py tests/test_service.py
git commit -m "feat: recall tbox rules with object types"
```

---

## Task 4: Extend existing discovery tools for Rules

**Files:**

- Create: `src/oda/rules/introspection.py`
- Modify: `src/oda/abox/exploration.py`
- Modify: `src/oda/context/relate.py`
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/transport/rest/app.py`
- Modify: `tests/test_service.py`
- Modify: `tests/test_relate.py`

**Interfaces:**

```python
def OdaService.expand(concept: str, kind: OntologyKind | None = None) -> dict: ...
def OdaService.list_concepts(
    domain: str | None = None,
    kind: OntologyKind | None = None,
) -> dict: ...
def OdaService.relate(
    concept_a: str,
    concept_b: str,
    kind_a: OntologyKind | None = None,
    kind_b: OntologyKind | None = None,
) -> dict: ...
```

- [ ] **Step 1: Write failing discovery tests**

Assert Rule expansion exposes semantics, inputs/constants, dependencies, implementation presence, snapshot hash, and evaluability. Assert an omitted `kind` with colliding names raises `ambiguous_concept` and returns both candidates in error details. Assert `list_concepts` supports both kinds and kind filtering. Assert `ontology_domains` reports `object_type_count` and `rule_count`.

Add relation tests for edge types `subject`, `uses_object`, and `uses_rule`, including Rule-to-Rule and Rule-to-Object paths. Add `property_lookup(...)["used_by_rules"]` where a Rule query structurally references the property path.

- [ ] **Step 2: Confirm tests fail**

Run: `uv run pytest tests/test_service.py tests/test_relate.py -q`

- [ ] **Step 3: Implement one kind-aware resolver**

`RuleIntrospection.resolve(name, kind)` is the only collision-resolution implementation. Object Type expansion continues through `ExplorationOperations`; Rule expansion is read-only and never touches A-Box data. `relate` builds a graph whose node identity is `(kind, name)`, while response nodes always include `kind`.

- [ ] **Step 4: Run and commit**

Run: `uv run pytest tests/test_service.py tests/test_relate.py tests/test_api.py -q`

```bash
git add src/oda/rules/introspection.py src/oda/abox/exploration.py src/oda/context/relate.py src/oda/application/service.py src/oda/transport/rest/app.py tests/test_service.py tests/test_relate.py
git commit -m "feat: make ontology discovery rule aware"
```

---

## Task 5: Bind typed templates and compile a backend-neutral RulePlan

**Files:**

- Create: `src/oda/rules/templates.py`
- Create: `src/oda/rules/plan.py`
- Create: `src/oda/rules/compiler.py`
- Create: `src/oda/rules/results.py`
- Create: `src/oda/abox/query/validation.py`
- Modify: `src/oda/abox/backends/relational/compiler.py`
- Modify: `src/oda/tbox/loader.py`
- Create: `tests/test_rule_templates.py`
- Create: `tests/test_rule_compiler.py`
- Modify: `tests/test_query_dsl.py`

**Interfaces:**

```python
SubjectKey = tuple[tuple[str, Any], ...]

@dataclass(frozen=True)
class QueryNode:
    id: str
    query: Query
    scope_bindings: tuple[tuple[str, str], ...]

@dataclass(frozen=True)
class DependencyRuleNode:
    id: str
    rule: str
    inputs: Mapping[str, Any]

@dataclass(frozen=True)
class SetNode:
    id: str
    operator: RuleSetOperator
    inputs: tuple[str, ...]

RulePlanNode = QueryNode | DependencyRuleNode | SetNode

@dataclass(frozen=True)
class RulePlan:
    rule: str
    subject: str
    subject_key_parts: tuple[str, ...]
    nodes: tuple[RulePlanNode, ...]
    result_step: str
    assessed_step: str | None
    result_binding: RuleResultDef
    bound_inputs: Mapping[str, Any]
    outcome: RuleOutcomeDef

def bind_rule_values(rule: RuleDef, raw_inputs: Mapping[str, Any]) -> dict[str, Any]: ...
def bind_template(template: Any, inputs: Mapping[str, Any], constants: Mapping[str, Any]) -> Any: ...

class RuleCompiler:
    def validate_definition(self, rule_name: str) -> None: ...
    def compile(self, rule_name: str, inputs: Mapping[str, Any]) -> RulePlan: ...

def validate_query_semantics(tbox: TBox, query: Query) -> None: ...
```

- [ ] **Step 1: Write failing binder tests**

Test scalar coercion, missing required input, unknown input, enum validation, immutable constants, recursive list/dict binding, unknown template reference, and rejection of interpolation such as `"before-$input.date"` as a reference. Exact reference nodes must contain one key only.

- [ ] **Step 2: Write failing compiler tests**

Cover single Query normalization to a `QueryNode(id="result")`; workflow topological order; all three set operators; Query DSL validation after binding; unknown property/link paths; undeclared query concept; dependency subject incompatibility; exact subject-key coverage; workflow scope binding validation; and static `validate_definition()` using deterministic typed sample values.

- [ ] **Step 3: Confirm tests fail**

Run: `uv run pytest tests/test_rule_templates.py tests/test_rule_compiler.py -q`

- [ ] **Step 4: Implement safe scalar binding**

Map each `ScalarType` to one Pydantic `TypeAdapter`. Decimal/date/datetime/time/UUID values remain typed internally and serialize with `mode="json"` at tool boundaries. The binder walks mappings/lists and replaces only an exact one-key reference node. It never evaluates strings, expressions, or code.

- [ ] **Step 5: Extract backend-neutral Query semantic validation**

Move ontology-name, property-path, aggregate-alias, compare-path, and relationship-path checks that do not construct SQL into `abox/query/validation.py`. Call the same validator from both `build_query()` and `RuleCompiler`; keep SQL expression construction in the relational compiler. This prevents Rule validation from depending on PostgreSQL and prevents the two validation paths from drifting.

- [ ] **Step 6: Implement deterministic RulePlan compilation**

For a single Query, assign step ID `result`. For a workflow, topologically sort steps using declaration order as the stable tie-breaker. Bind Query templates before `Query.model_validate()`. Store dependency Rules as nodes but validate dependency order and subject compatibility through `RuleRegistry`.

`validate_definition()` supplies fixed type-correct sample inputs (`1970-01-01`, zero, false, first enum literal, zero UUID) only to prove the template and Query schema compile; it does not execute a query or claim business correctness.

- [ ] **Step 7: Wire static implementation validation into T-Box loading**

After Pydantic and reference validation succeeds, `parse_tbox()` calls `RuleCompiler.validate_definition()` for every declared implementation in normal and strict modes. Surface all paths through `TBoxError.errors`; this is deterministic and performs no database/backend operation. Strict mode adds authoring completeness checks but does not require semantic-only Rules to become executable.

- [ ] **Step 8: Run and commit**

Run: `uv run pytest tests/test_rule_templates.py tests/test_rule_compiler.py tests/test_query_dsl.py -q`

```bash
git add src/oda/rules/templates.py src/oda/rules/plan.py src/oda/rules/compiler.py src/oda/rules/results.py src/oda/abox/query/validation.py src/oda/abox/backends/relational/compiler.py src/oda/tbox/loader.py tests/test_rule_templates.py tests/test_rule_compiler.py tests/test_query_dsl.py
git commit -m "feat: compile rules into backend neutral plans"
```

---

## Task 6: Evaluate single-Query Rules with evidence and three-state decisions

**Files:**

- Create: `src/oda/rules/evaluator.py`
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/errors.py`
- Create: `tests/test_rule_evaluator.py`
- Create: `tests/fixtures/tbox_rules.yaml`

**Interfaces:**

```python
DecisionState = Literal["matched", "not_matched", "indeterminate"]

@dataclass(frozen=True)
class RuleEvidence:
    step: str
    ref: dict[str, Any]

@dataclass(frozen=True)
class RuleMatch:
    subject: dict[str, Any]
    values: dict[str, Any]
    evidence: tuple[RuleEvidence, ...]

class RuleEvaluator:
    def evaluate(
        self,
        rule: str,
        inputs: Mapping[str, Any],
        subjects: Sequence[Mapping[str, Any]] | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        include_evidence: bool = True,
        explain: bool = False,
    ) -> dict[str, Any]: ...
```

`OdaService.evaluate_rule()` delegates to a constructed `RuleEvaluator`; it contains no inline evaluation logic.

- [ ] **Step 1: Write failing semantic-only and positive-match tests**

Use the synthetic fixture with `Customer`, `BalanceSnapshot`, and a deterministic `CustomerBalanceDecline` Rule. Assert semantic-only evaluation raises `rule_not_executable`; invalid inputs raise `rule_input_missing`/`rule_input_invalid`; a matching row returns subject key, outcome, result values, row ref, snapshot hash, and stable evaluation fingerprint.

- [ ] **Step 2: Write failing scoped-decision tests**

For a single-key subject, batch scope through `$in`. For a composite-key subject, execute one bounded Query per subject so independent `$in` filters cannot create Cartesian false matches. Assert:

- returned decisions preserve requested subject order;
- present match is `matched`;
- absent match without `assessed_step` is `indeterminate`;
- incomplete or unknown key objects raise `rule_scope_invalid`;
- callers cannot scope through undeclared query paths.

- [ ] **Step 3: Confirm tests fail**

Run: `uv run pytest tests/test_rule_evaluator.py -q`

- [ ] **Step 4: Implement one-node execution and result binding**

Invoke an injected Query runner equivalent to `service.query(dsl, include_refs=True)`. Convert result rows to canonical `SubjectKey` tuples using `result.subject_key`. Keep every non-`ref` field as result values; attach item refs or the aggregate-level response ref with the producing step ID.

If a scope binding path already exists in authored `where`, reject it with `rule_scope_invalid` instead of silently weakening either predicate.

- [ ] **Step 5: Implement fingerprints and cursors**

The evaluation fingerprint hashes canonical JSON containing T-Box snapshot, Rule name, bound inputs, normalized subject scope, and implementation. It excludes page cursor, page size, and `include_evidence`.

The Rule cursor is URL-safe base64 JSON containing `version`, `fingerprint`, and result `offset`. Decode and verify the fingerprint; reject malformed or cross-evaluation cursors with `rule_scope_invalid`. Unscoped results are sorted by subject Key before slicing so re-evaluation yields stable pages.

- [ ] **Step 6: Run and commit**

Run: `uv run pytest tests/test_rule_evaluator.py tests/test_service.py -q`

```bash
git add src/oda/rules/evaluator.py src/oda/application/service.py src/oda/errors.py tests/test_rule_evaluator.py tests/fixtures/tbox_rules.yaml
git commit -m "feat: evaluate single query rules"
```

---

## Task 7: Extract query workflows and execute Rule dependencies/set composition

**Files:**

- Create: `src/oda/application/workflows.py`
- Modify: `src/oda/agent/tool_runner.py`
- Modify: `src/oda/rules/evaluator.py`
- Modify: `src/oda/rules/compiler.py`
- Create: `tests/test_workflows.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_rule_evaluator.py`

**Interfaces:**

```python
class QueryRunner(Protocol):
    def __call__(self, query: dict[str, Any], cursor: str | None = None, *, include_refs: bool = True) -> dict[str, Any]: ...

class QueryWorkflowExecutor:
    def execute(self, steps: Sequence[Mapping[str, Any]]) -> dict[str, Any]: ...

@dataclass
class RuleStepResult:
    records: dict[SubjectKey, RuleMatch]
    assessed: set[SubjectKey]
    complete: bool
```

- [ ] **Step 1: Protect current Demo workflow behavior with extraction tests**

Move the existing binding/skip/error cases from `tests/test_demo_agent.py` into `tests/test_workflows.py`, keeping the public result shape and error codes unchanged. Add one Demo test proving `plan_query` still delegates workflow execution and includes execution output.

- [ ] **Step 2: Confirm extraction tests fail against the absent module**

Run: `uv run pytest tests/test_workflows.py tests/test_demo_agent.py -q`

- [ ] **Step 3: Extract without changing behavior**

Move `_execute_query_workflow` from `agent/tool_runner.py` into `application/workflows.py`. Inject a Query runner instead of importing `OdaService`, preventing application-to-transport coupling. `tool_runner.py` constructs and calls the executor.

- [ ] **Step 4: Write failing Rule workflow tests**

Cover nested Rule dependency evaluation, `all_of`, `any_of`, and `exclude`; evidence union/deduplication; `assessed_step` producing `not_matched`; absence from both sets producing `indeterminate`; dependency depth budget; and subject-compatible Rule dependencies.

Add mandatory completeness cases:

```python
def test_truncated_intermediate_step_fails_closed() -> None:
    with pytest.raises(OdaError) as exc:
        evaluator.evaluate("CompositeRule", inputs={})
    assert exc.value.code == "rule_evaluation_incomplete"

def test_row_limit_pages_are_exhausted_before_set_composition() -> None:
    # next_cursor pages are followed until complete within max_intermediate_rows
```

- [ ] **Step 5: Execute RulePlan nodes deterministically**

Query nodes produce keyed record sets. Dependency Rule nodes recursively evaluate with inherited compatible subject scope and explicitly bound inputs. Set nodes implement:

```python
all_of = set.intersection(*inputs)
any_of = set.union(*inputs)
exclude = inputs[0].difference(*inputs[1:])
```

Set nodes produce subject membership rather than a new row shape, so their `values` mapping is empty. For `all_of`/`any_of`, merge and deduplicate evidence in input order. For `exclude`, retain evidence from the first input only. `assessed_step` contributes assessability, never positive evidence. Single Query result steps retain their row values.

Follow `next_cursor` until a node is complete or the cumulative row budget is exhausted. A truncation reason without a usable next cursor fails closed. An empty complete result is valid.

- [ ] **Step 6: Run and commit**

Run: `uv run pytest tests/test_workflows.py tests/test_demo_agent.py tests/test_rule_evaluator.py -q`

```bash
git add src/oda/application/workflows.py src/oda/agent/tool_runner.py src/oda/rules/evaluator.py src/oda/rules/compiler.py tests/test_workflows.py tests/test_demo_agent.py tests/test_rule_evaluator.py
git commit -m "feat: execute composite rule workflows"
```

---

## Task 8: Add adapter capability and relational RulePlan optimization

**Files:**

- Modify: `src/oda/abox/backends/base.py`
- Create: `src/oda/abox/backends/relational/rule_compiler.py`
- Modify: `src/oda/rules/evaluator.py`
- Create: `tests/test_relational_rule_compiler.py`
- Modify: `tests/test_rule_evaluator.py`

**Interfaces:**

```python
class RulePlanOptimizer(Protocol):
    name: str
    def supports(self, plan: RulePlan, *, include_evidence: bool) -> bool: ...
    def execute(self, plan: RulePlan, budget: RuleBudget) -> RuleStepResult: ...

class RelationalRulePlanOptimizer:
    name = "relational"
```

- [ ] **Step 1: Write optimizer equivalence tests**

For eligible plans containing Query and set nodes over one common subject Key, assert native and fallback executions return identical complete result records for `all_of`, `any_of`, and `exclude` (`values` and evidence are empty for these set-produced results). Assert scoped composite keys, dependency nodes, deferred traverses, and `include_evidence=True` report unsupported and use fallback.

- [ ] **Step 2: Confirm tests fail**

Run: `uv run pytest tests/test_relational_rule_compiler.py tests/test_rule_evaluator.py -q`

- [ ] **Step 3: Implement a narrow, safe relational optimizer**

Compile eligible Query nodes with the existing relational Query compiler, project only common subject-key columns, turn them into CTEs, and compose them with SQLAlchemy `intersect()`, `union()`, and `except_()`. Apply `max_intermediate_rows + 1` only after composition. Never parse or interpolate SQL strings.

If any eligibility check fails, return control to fallback before database execution. If native execution returns more than the budget, raise `rule_evaluation_incomplete`; do not silently truncate.

- [ ] **Step 4: Run and commit**

Run: `uv run pytest tests/test_relational_rule_compiler.py tests/test_rule_evaluator.py tests/test_executor.py -q`

```bash
git add src/oda/abox/backends/base.py src/oda/abox/backends/relational/rule_compiler.py src/oda/rules/evaluator.py tests/test_relational_rule_compiler.py tests/test_rule_evaluator.py
git commit -m "feat: optimize eligible relational rule plans"
```

---

## Task 9: Enforce Rule budgets and expose metrics, traces, and readiness

**Files:**

- Modify: `src/oda/runtime/config.py`
- Modify: `oda.config.example.yaml`
- Modify: `.env.example`
- Modify: `src/oda/rules/evaluator.py`
- Modify: `src/oda/application/readiness.py`
- Modify: `src/oda/application/service.py`
- Modify: `src/oda/runtime/metrics.py`
- Modify: `tests/test_config.py`
- Modify: `tests/test_metrics.py`
- Modify: `tests/test_readiness.py`
- Modify: `tests/test_rule_evaluator.py`

**Interfaces:**

```python
class RuleConfig(BaseModel):
    max_steps: int = Field(default=12, ge=1)
    max_dependency_depth: int = Field(default=5, ge=1)
    max_subjects_per_call: int = Field(default=1000, ge=1)
    max_intermediate_rows: int = Field(default=10000, ge=1)
    max_matches_per_page: int = Field(default=500, ge=1)
    timeout_seconds: float = Field(default=30.0, gt=0)
```

- [ ] **Step 1: Write failing configuration/budget tests**

Assert YAML and `ODA_RULES_*` environment overrides; subject count, page size, step count, dependency depth, row count, and wall-clock timeout failures; and that all such incomplete evaluations use structured error details containing Rule and step identity.

- [ ] **Step 2: Write failing observability/readiness tests**

Assert these metrics and only their low-cardinality labels:

```text
oda_rule_evaluations_total{status}
oda_rule_evaluation_duration_seconds{status}
oda_rule_matches_total
oda_rule_evaluation_steps_total{step_type}
oda_rule_evaluation_incomplete_total{reason}
```

Assert traces contain `rule_evaluation_started`, `rule_plan_compiled`, `rule_step_started`, `rule_step_finished`, and `rule_evaluation_finished` with Rule name in payload, never metric labels.

Readiness must return:

```json
{
  "rules": {
    "total": 4,
    "semantic_only": 1,
    "declared_executable": 3,
    "backend_available": 2,
    "backend_unavailable": 1,
    "status": "degraded"
  }
}
```

Semantic-only Rules do not degrade readiness; unsupported declared implementations do.

- [ ] **Step 3: Implement cumulative budget state**

Use one monotonic deadline and counters shared through dependency recursion. One external evaluation is one admitted tool call, but every node increments internal step/row counts. Never reset budgets for a dependency Rule.

- [ ] **Step 4: Implement capability readiness**

Compile each declared implementation statically and ask the active optimizer/fallback whether it is executable. Readiness performs no Rule query. Preserve existing T-Box/database/pgvector checks and add the Rule summary alongside them.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_config.py tests/test_metrics.py tests/test_readiness.py tests/test_rule_evaluator.py -q`

```bash
git add src/oda/runtime/config.py oda.config.example.yaml .env.example src/oda/rules/evaluator.py src/oda/application/readiness.py src/oda/application/service.py src/oda/runtime/metrics.py tests/test_config.py tests/test_metrics.py tests/test_readiness.py tests/test_rule_evaluator.py
git commit -m "feat: harden rule evaluation operations"
```

---

## Task 10: Publish `evaluate_rule` through canonical REST, MCP, and Demo contracts

**Files:**

- Modify: `src/oda/transport/rest/app.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `src/oda/transport/mcp.py`
- Modify: `src/oda/agent/tool_runner.py`
- Modify: `src/oda/agent/prompts.py`
- Modify: `src/oda/agent/trace.py`
- Modify: `src/oda/errors.py`
- Modify: `tests/test_api.py`
- Modify: `tests/test_mcp.py`
- Modify: `tests/test_tool_contracts.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_cli.py`

**Interfaces:**

```python
class EvaluateRuleRequest(BaseModel):
    rule: str
    inputs: dict[str, Any] = Field(default_factory=dict)
    subjects: list[dict[str, Any]] | None = None
    limit: int | None = None
    cursor: str | None = None
    include_evidence: bool = True
    explain: bool = False
```

Also extend existing request contracts:

```python
class RecallRequest(BaseModel):
    ...
    kinds: list[OntologyKind] | None = None

class ExpandRequest(BaseModel):
    concept: str
    kind: OntologyKind | None = None

class ListConceptsRequest(BaseModel):
    domain: str | None = None
    kind: OntologyKind | None = None
```

- [ ] **Step 1: Write failing transport/contract tests**

Assert the canonical ordered contract registry contains the existing 12 tools plus `evaluate_rule`; REST route and MCP registration sets match it; generated Demo schemas derive from it; success and each new public error use the normal envelope; MCP smoke output lists 13 tools.

- [ ] **Step 2: Confirm tests fail**

Run: `uv run pytest tests/test_api.py tests/test_mcp.py tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_cli.py -q`

- [ ] **Step 3: Add the one public tool consistently**

Add `/tools/evaluate_rule`, FastMCP `evaluate_rule`, and `_run_tool` dispatch. Route every invocation through `service.admit_tool("evaluate_rule")`. Add these error codes to the canonical contract and `repair_hint()`:

```text
unknown_rule
rule_not_executable
rule_input_missing
rule_input_invalid
rule_dependency_cycle
rule_backend_unsupported
rule_scope_invalid
rule_evaluation_incomplete
```

- [ ] **Step 4: Update Demo guidance without business-specific examples**

The system prompt says recall can return Object Types and Rules, expand a relevant Rule before evaluating it, use semantic-only Rules as business context, and never claim they were deterministically evaluated. Do not add banking, Chinook, English-keyword, or language-specific heuristics.

Trace summaries show Rule, state/match count, step count, and incomplete reason; full structured payload remains expandable.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_api.py tests/test_mcp.py tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_cli.py -q`

```bash
git add src/oda/transport/rest/app.py src/oda/transport/rest/contracts.py src/oda/transport/mcp.py src/oda/agent/tool_runner.py src/oda/agent/prompts.py src/oda/agent/trace.py src/oda/errors.py tests/test_api.py tests/test_mcp.py tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_cli.py
git commit -m "feat: expose rule evaluation tool"
```

---

## Task 11: Show Rules in the read-only Demo ontology modal

**Files:**

- Modify: `src/oda/transport/web/app.py`
- Modify: `src/oda/transport/web/static/index.html`
- Modify: `src/oda/transport/web/static/app.js`
- Modify: `src/oda/transport/web/static/style.css`
- Modify: `tests/test_web.py`

- [ ] **Step 1: Write failing ontology endpoint tests**

Assert `/ontology` includes Rule summary counts and Rule entries with name, code, display name, domains, subject, statement, outcome, dependencies, typed constants/inputs, semantic-only/evaluable state, and collapsed implementation data. It must not execute Rules or expose SQL/credentials.

- [ ] **Step 2: Add a browser-independent DOM contract test**

Assert `index.html` has a `Rules` ontology tab/panel and `app.js` renders semantic-only/evaluable badges, dependency chips, constants/inputs tables, and an implementation `<details>` node.

- [ ] **Step 3: Confirm tests fail**

Run: `uv run pytest tests/test_web.py -q`

- [ ] **Step 4: Implement the read-only UI**

Keep Ontology as the existing modal, not a side-pane tab. Add `Rules` beside Overview/T-Box/A-Box. Overview adds total/evaluable/semantic-only Rule cards. Use the current light theme, responsive modal scrolling, and native `<details>` disclosure; add no framework dependency.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_web.py -q`

```bash
git add src/oda/transport/web/app.py src/oda/transport/web/static/index.html src/oda/transport/web/static/app.js src/oda/transport/web/static/style.css tests/test_web.py
git commit -m "feat: browse tbox rules in demo"
```

---

## Task 12: Synchronize authoring, tool, configuration, and operations documentation

**Files:**

- Modify: `README.md`
- Modify: `CAPABILITIES.md`
- Modify: `docs/AUTHORING_TBOX.md`
- Modify: `docs/CONFIGURATION.md`
- Modify: `docs/OPERATIONS.md`
- Regenerate: `docs/TOOLS.md`
- Regenerate: `docs/generated/tool-contracts.json`
- Modify: `docs/METRICS.md`
- Modify: `docs/SLO.md`
- Modify: `examples/chinook/tbox.yaml`
- Modify: `tests/test_docs.py`
- Modify: `tests/test_tbox_rules.py`

- [ ] **Step 1: Add a synthetic executable Rule to the tracked Chinook example**

Upgrade `examples/chinook/tbox.yaml` to v3 without changing existing Object Type semantics. Add one generic, objectively evaluable Rule such as `HighValueInvoice` using an immutable decimal threshold and a single Query implementation. This is a smoke fixture, not a product-specific planning heuristic.

- [ ] **Step 2: Document exact authoring boundaries**

`AUTHORING_TBOX.md` explains semantic-only versus executable Rules, statement/outcome, constants versus inputs, exact template nodes, single Query/workflow forms, subject-key/result/scope bindings, assessed sets, cycles, and lint/strict validation. Include complete valid YAML for semantic-only, single Query, and composite Rule forms.

`CONFIGURATION.md` documents every `rules.*` threshold and environment variable. `OPERATIONS.md` documents readiness degradation, errors, metrics, traces, and pagination. `TOOLS.md` is regenerated from the canonical registry, not edited by hand.

- [ ] **Step 3: Update product positioning accurately**

README and capabilities state that Oda supports deterministic Rules expressible by its current Query DSL and bounded orchestration. Do not claim a general-purpose rule engine, continuous evaluation, arbitrary SQL execution, or complete industrial coverage.

- [ ] **Step 4: Regenerate and check contracts**

Run:

```bash
uv run oda docs sync
uv run oda docs check
uv run oda validate --strict --tbox examples/chinook/tbox.yaml
uv run oda tbox-lint --tbox examples/chinook/tbox.yaml
```

Expected: generated artifacts are current; strict validation succeeds; lint has no Rule error-level findings.

- [ ] **Step 5: Run and commit**

Run: `uv run pytest tests/test_docs.py tests/test_tbox_rules.py tests/test_tool_contracts.py -q`

```bash
git add README.md CAPABILITIES.md docs examples/chinook/tbox.yaml tests/test_docs.py tests/test_tbox_rules.py
git commit -m "docs: document first class tbox rules"
```

---

## Task 13: End-to-end verification and contract audit

**Files:**

- Modify only files required by failures discovered in this task.

- [ ] **Step 1: Run static repository checks**

```bash
git diff --check
uv run oda docs check
uv run oda validate --strict --tbox examples/chinook/tbox.yaml
```

Expected: no whitespace errors, stale generated contracts, or strict T-Box errors.

- [ ] **Step 2: Run all Rule-focused tests together**

```bash
uv run pytest \
  tests/test_tbox_rules.py \
  tests/test_rule_templates.py \
  tests/test_rule_compiler.py \
  tests/test_rule_evaluator.py \
  tests/test_relational_rule_compiler.py \
  tests/test_workflows.py \
  tests/test_recall.py \
  tests/test_relate.py \
  tests/test_api.py \
  tests/test_mcp.py \
  tests/test_tool_contracts.py \
  tests/test_web.py -q
```

Expected: PASS with semantic-only discovery, deterministic evaluation, scoped decisions, evidence, pagination, set composition, transport consistency, and browser payload coverage.

- [ ] **Step 3: Run the complete suite**

Run: `uv run pytest -q`

Expected: PASS. If PostgreSQL-dependent tests are skipped because their configured service is unavailable, report the exact skipped count and separately run them against the local project database before claiming relational verification.

- [ ] **Step 4: Run MCP and Demo smoke checks**

```bash
uv run oda mcp --print-config --tbox examples/chinook/tbox.yaml --abox "$ODA_ABOX"
uv run oda mcp smoke-test --tbox examples/chinook/tbox.yaml --abox "$ODA_ABOX"
uv run oda demo --cli --tbox examples/chinook/tbox.yaml --abox "$ODA_ABOX"
```

Expected: MCP output lists 13 tools including `evaluate_rule`; smoke recall finds the example Rule; Demo can expand and evaluate it without generated SQL or system prompts leaking into user-facing output.

- [ ] **Step 5: Audit public behavior against the spec**

Verify every included product-boundary item has a test and every excluded item remains absent. Confirm Rule names are absent from Prometheus labels, Rule Matches are not persisted, semantic-only evaluation fails explicitly, and intermediate truncation never returns a complete-looking result.

- [ ] **Step 6: Make the final implementation commit if verification required fixes**

Stage only Rule-related fixes and leave `.github/workflows/ci.yml` untouched unless the user separately authorizes that workflow change.

```bash
git status --short
git commit -m "fix: complete tbox rule integration"
```

Skip the commit when verification made no tracked changes.
