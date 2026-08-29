# Modeled SQL Objective Regression Remediation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Chinook objective workload expressible with safe, ANSI-like Modeled SQL, reduce avoidable agent retries, and turn its live trace into a durable regression gate.

**Architecture:** Keep Modeled SQL as the only public read surface: T-Box Object Types compile to Semantic Models, SQLGlot validates the portable profile, and the PostgreSQL rewriter remains the only physical-SQL boundary. Preserve canonical Links for Model-to-Model navigation. Introduce the narrowly defined term **Derived Relation** for the typed output of a CTE or subquery: two Derived Relations may join on compatible, explicitly projected output columns; a Derived Relation never becomes a T-Box Link and cannot reveal a physical identifier.

**Tech Stack:** Python 3.12, SQLGlot, SQLAlchemy, PostgreSQL/pgvector, pytest, existing Chinook demo evaluator.

**Spec:** `docs/superpowers/specs/2026-08-29-modeled-sql-query-design.md` (§6), amended by the live evidence in `/private/tmp/oda-chinook-objective-report.json` generated on 2026-08-29.

## Global Constraints

- Do not reintroduce the retired Query DSL, a permanent semantic-query IR, or raw physical SQL as a public API.
- Keep `query_abox` read-only; preserve the SQLGlot parse → validate → rewrite → execute boundary.
- Keep Model-to-Model navigation and correlated Model `EXISTS` tied to T-Box canonical Links.
- Keep internal `__oda_*` keys unavailable outside validator-generated canonical Link fragments.
- Profile additions use portable ANSI-like spelling; PostgreSQL-only functions and type names remain rejected.
- Do not create an `Employee`–`Customer` identity Link from matching names or email addresses. Identity is a business assertion, not an inferred foreign-key relationship.
- Retain row, offset, response-byte, statement-timeout, and aggregate fan-out protections.

## Success Measures

- `COUNT(*)`, nested `MAX(...)`, and `EXTRACT(YEAR FROM datetime)` have parser/validator/rewrite/service regression coverage and execute on Chinook PostgreSQL.
- A projection wildcard remains rejected while `COUNT(*)` is accepted; a source spelling alias such as `SUBSTR` remains rejected while `SUBSTRING` is accepted.
- A safe CTE-to-CTE Derived Relation join is accepted; Model-to-Model ad-hoc joins, CTE-to-Model ad-hoc joins, cross joins, expressions in derived `ON`, and incompatible derived columns remain rejected.
- The 30-question objective run has zero unrepaired tool failures and no `wound_down` for `highest_sales_month`, `best_selling_track`, or `employees_also_customers` in the recorded run. Live LLM output is telemetry, not a deterministic CI assertion.
- The objective date question matches the loaded Chinook fixture's documented 2021–2025 time range.

---

### Task 1: Lock the semantic boundary and document the Derived Relation decision

**Files:**
- Create: `docs/adr/0011-derived-relations-in-modeled-sql.md`
- Modify: `CONTEXT.md`
- Modify: `docs/SPEC.md:254-315`
- Test: `tests/test_docs.py`

**Interfaces:**
- Consumes: the existing definitions of Link, Semantic Model, and Modeled SQL in `CONTEXT.md`.
- Produces: an approved definition of `Derived Relation`: a typed CTE/subquery result whose columns are explicit Modeled SQL output labels; it is neither an Object Type nor a Link.

- [ ] **Step 1: Write the failing documentation contract test**

```python
def test_spec_distinguishes_canonical_links_from_derived_relations() -> None:
    spec = Path("docs/SPEC.md").read_text(encoding="utf-8")
    assert "Derived Relation" in spec
    assert "Model-to-Model" in spec and "canonical Link" in spec
```

- [ ] **Step 2: Run the test to verify the missing contract**

Run: `uv run pytest tests/test_docs.py::test_spec_distinguishes_canonical_links_from_derived_relations -q`

Expected: FAIL because the term and boundary are not yet documented.

- [ ] **Step 3: Record ADR 0011 and glossary language**

Add ADR 0011 with these decisions:

```text
Derived Relation = a CTE/subquery's explicitly labelled, typed result.
Allowed join = INNER or LEFT Derived Relation ↔ Derived Relation on AND-ed
compatible output-column equalities only.
Still forbidden = Model ↔ Model ad-hoc joins, Model ↔ Derived Relation
ad-hoc joins, CROSS joins, raw source expressions in ON, and inferred identity.
```

Add the same implementation-free definition to `CONTEXT.md`, and amend the Modeled SQL section of `docs/SPEC.md` to distinguish a canonical Link navigation from a Derived Relation comparison.

- [ ] **Step 4: Re-run the contract test**

Run: `uv run pytest tests/test_docs.py::test_spec_distinguishes_canonical_links_from_derived_relations -q`

Expected: PASS.

- [ ] **Step 5: Commit the decision**

```bash
git add CONTEXT.md docs/SPEC.md docs/adr/0011-derived-relations-in-modeled-sql.md tests/test_docs.py
git commit -m "docs: define modeled sql derived relations"
```

### Task 2: Repair portable aggregate primitives without admitting projection wildcards

**Files:**
- Modify: `src/oda/abox/modeled_sql/profile.py:288-390`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_modeled_sql_execute.py`

**Interfaces:**
- Consumes: `validate_read_profile(statement, source_sql=...)` and the public source-spelling allowlist.
- Produces: accepted `COUNT(*)` and nested `MAX(...)`; rejected projection `SELECT *` and non-public spellings such as `SUBSTR(...)`.

- [ ] **Step 1: Write failing validator tests**

```python
def test_accepts_count_star_but_rejects_projection_star(catalog, query_config) -> None:
    parse_and_validate_modeled_sql(
        "SELECT COUNT(*) AS customer_count FROM Customer AS c", {}, catalog, query_config
    )
    with pytest.raises(OdaError, match="wildcard projection"):
        parse_and_validate_modeled_sql("SELECT * FROM Customer AS c", {}, catalog, query_config)

def test_accepts_max_inside_a_nested_subquery(catalog, query_config) -> None:
    parse_and_validate_modeled_sql(
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
        "WHERE i.total = (SELECT MAX(i2.total) AS maximum_total FROM Invoice AS i2)",
        {}, catalog, query_config,
    )
```

- [ ] **Step 2: Run the focused tests and observe the known failures**

Run: `uv run pytest tests/test_modeled_sql_validate.py -k 'count_star or nested_subquery' -q`

Expected: `COUNT(*)` fails because all `exp.Star` nodes are rejected; nested `MAX` fails because the spelling scanner counts the `= (` subquery opener as a function token.

- [ ] **Step 3: Implement the smallest profile changes**

In `profile.py`:

```python
if isinstance(node, exp.Star) and not isinstance(node.parent, exp.Count):
    raise _profile_error(
        "does not allow wildcard projections.",
        "Project each public Property explicitly; COUNT(*) is allowed for row counts.",
    )
```

Change `_source_function_spellings` so it accepts only identifier/function-name tokens before `(`, rather than every token before `(`. In particular, `=` before a subquery parenthesis must not be appended to `token_spellings`. Keep the source-spelling allowlist check: `SUBSTRING` remains valid and `SUBSTR` remains invalid.

- [ ] **Step 4: Add a PostgreSQL execution regression**

```python
def test_executor_runs_count_star(engine, catalog, query_config) -> None:
    result = execute_modeled_sql(
        "SELECT COUNT(*) AS customer_count FROM Customer AS c", {}, catalog, engine, query_config
    )
    assert result.items == [{"customer_count": 3}]
```

- [ ] **Step 5: Run parser, execution, and service regressions**

Run: `uv run pytest tests/test_modeled_sql_validate.py tests/test_modeled_sql_execute.py tests/test_modeled_sql_service.py -q`

Expected: PASS; no test may permit `SELECT *` or a function spelling alias.

- [ ] **Step 6: Commit the aggregate primitive repair**

```bash
git add src/oda/abox/modeled_sql/profile.py tests/test_modeled_sql_validate.py tests/test_modeled_sql_execute.py
git commit -m "fix: support count star and nested aggregate spelling"
```

### Task 3: Add ANSI `EXTRACT` as the portable temporal bucketing primitive

**Files:**
- Modify: `src/oda/abox/modeled_sql/profile.py`
- Modify: `src/oda/abox/modeled_sql/validate.py`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_modeled_sql_rewrite.py`
- Modify: `tests/test_modeled_sql_service.py`
- Modify: `docs/SPEC.md:254-315`

**Interfaces:**
- Consumes: SQLGlot `exp.Extract`, whose `this` is `exp.Var(YEAR)` and whose `expression` is the temporal operand.
- Produces: `EXTRACT(YEAR|MONTH|DAY|HOUR|MINUTE|SECOND FROM temporal_expression)` with `int` output.

- [ ] **Step 1: Write failing parser and type tests**

```python
def test_extract_year_is_a_typed_portable_temporal_expression(catalog, query_config) -> None:
    query = parse_and_validate_modeled_sql(
        "SELECT EXTRACT(YEAR FROM i.invoice_date) AS invoice_year, "
        "SUM(i.total) AS revenue FROM Invoice AS i "
        "GROUP BY EXTRACT(YEAR FROM i.invoice_date)",
        {}, catalog, query_config,
    )
    assert query.output_labels == ("invoice_year", "revenue")

@pytest.mark.parametrize("sql", [
    "SELECT EXTRACT(EPOCH FROM i.invoice_date) AS value FROM Invoice AS i",
    "SELECT EXTRACT(YEAR FROM i.total) AS value FROM Invoice AS i",
])
def test_rejects_nonportable_or_nontemporal_extract(sql, catalog, query_config) -> None:
    with pytest.raises(OdaError):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)
```

- [ ] **Step 2: Run the focused tests**

Run: `uv run pytest tests/test_modeled_sql_validate.py -k extract -q`

Expected: FAIL because `Extract` is outside the AST allowlist and has no expression-type rule.

- [ ] **Step 3: Add only standard temporal fields and type semantics**

Add `Extract` to `_ALLOWED_NODE_NAMES`. In `_expression_type`, validate that `expression.this` is a `Var` in `{YEAR, MONTH, DAY, HOUR, MINUTE, SECOND}`, validate `expression.expression` as `date`, `time`, or `datetime`, and return `int`. Do not add `DATE_TRUNC`, `YEAR`, `strftime`, or PostgreSQL-specific temporal functions.

- [ ] **Step 4: Add rewrite/service coverage**

Use the grouped `EXTRACT(YEAR FROM ...)` query above in a rewrite golden test and a PostgreSQL service test. Assert that the physical SQL contains the source date mapping, never a physical table name supplied by the caller.

- [ ] **Step 5: Update authoring specification and run the focused suite**

Run: `uv run pytest tests/test_modeled_sql_validate.py tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_service.py -q`

Expected: PASS; old dialect spellings remain rejected.

- [ ] **Step 6: Commit the temporal profile addition**

```bash
git add src/oda/abox/modeled_sql/profile.py src/oda/abox/modeled_sql/validate.py tests/test_modeled_sql_validate.py tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_service.py docs/SPEC.md
git commit -m "feat: support portable extract expressions"
```

### Task 4: Permit safe Derived Relation joins while preserving canonical Link navigation

**Files:**
- Modify: `src/oda/abox/modeled_sql/validate.py:1540-1705`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_modeled_sql_relationships.py`
- Modify: `tests/test_modeled_sql_rewrite.py`

**Interfaces:**
- Consumes: typed `_ScopedRelation` CTE outputs and existing `_ensure_compatible` type validation.
- Produces: `INNER`/`LEFT` joins between two CTE or subquery aliases using only AND-ed `left.output = right.output` equalities.
- Preserves: `ValidatedJoin` canonical-Link records only for actual Model navigation; Derived Relation joins create no Link record and expose no internal columns.
- Test fixture: add a local `derived_relation_catalog` fixture with `Employee.email`, `Customer.email`, and compatible string output types. Do not depend on Chinook database rows for validator tests.

- [ ] **Step 1: Write failing positive and negative relationship tests**

```python
def test_accepts_typed_cte_to_cte_identity_comparison(catalog, query_config) -> None:
    parse_and_validate_modeled_sql(
        "WITH employee_email AS (SELECT LOWER(e.email) AS email FROM Employee AS e), "
        "customer_email AS (SELECT LOWER(c.email) AS email FROM Customer AS c) "
        "SELECT employee_email.email AS email FROM employee_email AS employee_email "
        "JOIN customer_email AS customer_email ON employee_email.email = customer_email.email",
        {}, catalog, query_config,
    )

@pytest.mark.parametrize("sql", [
    "WITH t AS (SELECT i.total AS total FROM Invoice AS i) SELECT i.invoice_id AS id FROM Invoice AS i JOIN t AS t ON i.total = t.total",
    "WITH a AS (SELECT i.total AS total FROM Invoice AS i), b AS (SELECT c.country AS country FROM Customer AS c) SELECT a.total AS total FROM a AS a JOIN b AS b ON a.total = b.country",
])
def test_rejects_unsafe_derived_relation_join(sql, catalog, query_config) -> None:
    with pytest.raises(OdaError):
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)
```

Define this test's `derived_relation_catalog` in the same test module and pass it to both the positive and negative cases; the existing generic `catalog` fixture intentionally has no `Employee` or `email` Properties.

- [ ] **Step 2: Run the tests to verify the current canonical-Link rejection**

Run: `uv run pytest tests/test_modeled_sql_validate.py tests/test_modeled_sql_relationships.py -k 'cte_to_cte or derived_relation' -q`

Expected: the positive CTE join fails with the canonical Link predicate error; Model↔CTE and incompatible-column cases fail.

- [ ] **Step 3: Implement the Derived Relation join branch**

Add a branch before `_canonical_join` that succeeds only when both join aliases are non-Model CTE/subquery relations. For every `ON` term require `exp.EQ(Column, Column)`, one column from each join alias, and compatible output types. Reject duplicate/unused terms, expressions, parameters, internal columns, CTE↔Model, Model↔Model, and `CROSS` joins with dedicated hints.

- [ ] **Step 4: Prove physical rewriting stays semantic**

Add a rewrite test for the positive CTE join. Assert that the generated SQL uses compiler-owned model projection CTEs and contains neither `chinook.*` supplied by the query nor `__oda_*` in public result columns.

- [ ] **Step 5: Run relationship, rewrite, and executor suites**

Run: `uv run pytest tests/test_modeled_sql_relationships.py tests/test_modeled_sql_validate.py tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py -q`

Expected: PASS; all existing canonical-Link rejection tests remain green.

- [ ] **Step 6: Commit the derived relation capability**

```bash
git add src/oda/abox/modeled_sql/validate.py tests/test_modeled_sql_validate.py tests/test_modeled_sql_relationships.py tests/test_modeled_sql_rewrite.py
git commit -m "feat: allow typed derived relation joins"
```

### Task 5: Teach the demo agent the real query profile and safe query recipes

**Files:**
- Modify: `src/oda/agent/prompts.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `docs/TOOLS.md`
- Create: `docs/MODELED_SQL_RECIPES.md`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_tool_contracts.py`

**Interfaces:**
- Consumes: public tool schemas and `get_ontology_entity` canonical Link fragments.
- Produces: agent-visible Modeled SQL recipes with no physical schema names and no extra tool.

- [ ] **Step 1: Write prompt/contract tests for required guidance**

```python
def test_demo_prompt_names_portable_aggregate_and_temporal_forms() -> None:
    assert "COUNT(*)" in SYSTEM_PROMPT
    assert "EXTRACT(YEAR FROM" in SYSTEM_PROMPT
    assert "SUBSTRING" in SYSTEM_PROMPT
    assert "SUBSTR" in SYSTEM_PROMPT
```

The accompanying contract test must assert that `query_abox` documents: explicit aliases, canonical Link joins for Models, CTE-to-CTE Derived Relation comparison, `CAST('2025-01-01' AS DATE)` for typed temporal literals, and `LIMIT <= 100`.

- [ ] **Step 2: Run prompt and contract tests to verify the absent recipes**

Run: `uv run pytest tests/test_demo_agent.py tests/test_tool_contracts.py -q`

Expected: FAIL until the public guidance contains the exact supported forms.

- [ ] **Step 3: Add concise, executable recipes**

Document these forms verbatim:

```sql
SELECT COUNT(*) AS customer_count FROM Customer AS c
SELECT EXTRACT(YEAR FROM i.invoice_date) AS year, SUM(i.total) AS sales
FROM Invoice AS i GROUP BY EXTRACT(YEAR FROM i.invoice_date)
SELECT t.track_id AS track_id, COUNT(*) AS sold
FROM Track AS t JOIN InvoiceLine AS line
ON t.__oda_track_id = line.__oda_track_key
GROUP BY t.track_id ORDER BY sold DESC LIMIT 1
```

Also document: use `SUBSTRING`, never `SUBSTR`; use `CAST(... AS VARCHAR)`, never `TEXT`; do not join a top-value CTE back to a Model when `ORDER BY ... LIMIT 1` answers the question; use a CTE-to-CTE join for a non-Link comparison such as normalized email.

- [ ] **Step 4: Make errors actionable without leaking mappings**

Change the wildcard-projection hint to distinguish `COUNT(*)` from forbidden projection `SELECT *`. Add dedicated repair hints for rejected Derived Relation joins and unsupported dialect functions. Do not include physical table/column names in any error or prompt.

- [ ] **Step 5: Run agent, contract, and transport tests**

Run: `uv run pytest tests/test_demo_agent.py tests/test_tool_contracts.py tests/test_api.py tests/test_mcp.py -q`

Expected: PASS.

- [ ] **Step 6: Commit the authoring guidance**

```bash
git add src/oda/agent/prompts.py src/oda/transport/rest/contracts.py docs/TOOLS.md docs/MODELED_SQL_RECIPES.md tests/test_demo_agent.py tests/test_tool_contracts.py
git commit -m "docs: add modeled sql agent query recipes"
```

### Task 6: Align the Chinook objective benchmark with the fixture and make trace regressions observable

**Files:**
- Modify: `examples/chinook/demo_questions.yaml`
- Modify: `examples/chinook/eval_demo.py`
- Modify: `examples/chinook/README.md`
- Modify: `tests/test_demo_trace_report.py`
- Create: `tests/test_chinook_objective_questions.py`

**Interfaces:**
- Consumes: `TraceQuestion`, evaluator records, and the current Chinook fixture whose invoice dates span 2021 through 2025.
- Produces: question metadata with deterministic trace assertions and a report summary that separates repaired, unrepaired, and terminal-quality risks.

- [ ] **Step 1: Write fixture and evaluator-contract tests**

```python
def test_annual_sales_objective_uses_chinook_fixture_window() -> None:
    questions = load_trace_questions("examples/chinook/demo_questions.yaml", region="objective")
    annual = next(item for item in questions if item.id == "annual_sales_2021_2025")
    assert "2021" in annual.question and "2025" in annual.question

def test_summary_reports_unrepaired_and_wound_down_questions() -> None:
    summary = summarize_records(sample_records)
    assert summary["unrepaired_question_ids"] == ["best_selling_track"]
    assert summary["wound_down_question_ids"] == ["highest_sales_month"]
```

- [ ] **Step 2: Run tests and observe current fixture/summary gaps**

Run: `uv run pytest tests/test_demo_trace_report.py tests/test_chinook_objective_questions.py -q`

Expected: FAIL because the question still says 2010–2013 and the summary has only aggregate counts.

- [ ] **Step 3: Update the benchmark, not the business data**

Rename `annual_sales_2010_2013` to `annual_sales_2021_2025` and ask “How did annual sales change from 2021 to 2025?”. Do not change the imported Chinook dates. Add a short README note that demo questions track the loaded fixture window.

Add `unrepaired_question_ids`, `wound_down_question_ids`, and per-question failure modes to the evaluator JSON summary. Preserve the existing report format fields so existing consumers continue to work.

- [ ] **Step 4: Add objective live-run acceptance metadata**

For `highest_sales_month`, `best_selling_track`, and `employees_also_customers`, add evaluator metadata requiring an `answer` outcome and zero unrepaired tool calls. The evaluator reports these assertions; it must not use an LLM judge or claim factual-answer correctness.

- [ ] **Step 5: Run evaluator unit tests**

Run: `uv run pytest tests/test_demo_trace_report.py tests/test_chinook_objective_questions.py -q`

Expected: PASS.

- [ ] **Step 6: Commit benchmark alignment**

```bash
git add examples/chinook/demo_questions.yaml examples/chinook/eval_demo.py examples/chinook/README.md tests/test_demo_trace_report.py tests/test_chinook_objective_questions.py
git commit -m "test: make chinook objective trace regressions explicit"
```

### Task 7: Verify the complete path and record the new baseline

**Files:**
- Modify: `docs/operations/metrics.md`
- Create: `docs/evaluations/chinook-objective-2026-08-29.md`

**Interfaces:**
- Consumes: the revised evaluator JSON, service metrics, and the Chinook Docker/PostgreSQL fixture.
- Produces: a dated, reproducible baseline with no hidden interpretation of a live model run as deterministic test truth.

- [ ] **Step 1: Run static and PostgreSQL regression suites**

Run:

```bash
uv run pytest tests/test_modeled_sql_validate.py tests/test_modeled_sql_relationships.py tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py tests/test_modeled_sql_service.py tests/test_demo_agent.py tests/test_demo_trace_report.py tests/test_chinook_objective_questions.py -q
ODA_REQUIRE_TEST_DB=1 uv run pytest tests/test_modeled_sql_execute.py tests/test_modeled_sql_service.py -q
```

Expected: PASS.

- [ ] **Step 2: Run the 30-question live trace once without code changes**

Run:

```bash
bash examples/chinook/eval-demo.sh --suite objective \
  --tbox examples/chinook/tbox.yaml \
  --abox "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook" \
  --json /private/tmp/oda-chinook-objective-post-remediation.json
```

Expected: 30 records, no unrepaired tool failure, no target-question `wound_down`; retain any remaining repaired failures as telemetry rather than hiding them.

- [ ] **Step 3: Check answer-evidence risks manually**

For `highest_sales_month`, confirm that the final successful query is aggregated and not based on a truncated invoice-row scan. For `best_selling_track`, confirm that the final successful query returns the complete leader/tie set. For `employees_also_customers`, confirm the conclusion is based on the CTE comparison and any required canonical purchase navigation.

- [ ] **Step 4: Publish only aggregate telemetry**

Document model name, run date, question count, tool-call count, failure modes, repaired/unrepaired counts, and the three manual evidence checks in `docs/evaluations/chinook-objective-2026-08-29.md`. Do not commit prompts, data rows, physical SQL, credentials, or full agent answers.

- [ ] **Step 5: Run final hygiene checks and commit**

Run:

```bash
git diff --check
uv run oda validate examples/chinook/tbox.yaml --strict
git status --short
```

Then:

```bash
git add docs/operations/metrics.md docs/evaluations/chinook-objective-2026-08-29.md
git commit -m "docs: record chinook objective remediation baseline"
```

## Self-Review

- **Spec coverage:** Tasks 2–4 address the confirmed language defects and the safe query extension; Task 5 addresses the agent's repeated contract violations; Task 6 addresses the question/fixture mismatch and missing quality telemetry; Task 7 proves the complete flow.
- **Safety:** No task permits a physical identifier, an unrestricted Model join, a raw join predicate, a write query, a custom DSL, or persistent IR.
- **Domain model:** Task 1 records that a Derived Relation is not a Link, and deliberately avoids asserting Employee–Customer identity from coincident data.
- **Regression evidence:** Every product change begins with a failing test, includes a focused execution command, and ends with a broader relevant suite. The live model run is explicitly outside deterministic CI.

## Execution Handoff

Plan complete and saved to `docs/superpowers/plans/2026-08-29-modeled-sql-objective-regression-remediation.md`.

Two execution options:

1. **Subagent-Driven (recommended)** — dispatch a fresh subagent per task, with review between tasks.
2. **Inline Execution** — execute tasks sequentially in this session with checkpoints after Tasks 2, 4, and 6.
