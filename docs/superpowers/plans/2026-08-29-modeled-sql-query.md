# Modeled SQL Query Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (- [ ]) syntax for tracking.

**Goal:** Replace Oda's public A-Box Query DSL with T-Box-grounded, read-only Modeled SQL compiled and validated with SQLGlot.

**Architecture:** A pinned T-Box snapshot compiles into immutable semantic Models and canonical Links. The service parses Modeled SQL into a SQLGlot AST, validates Oda's read profile against that catalog, rewrites Models to generated PostgreSQL CTEs, and executes bound parameters. No custom semantic-query IR or deployed DSL compatibility surface remains.

**Tech Stack:** Python 3.12, Pydantic v2, SQLAlchemy 2, PostgreSQL, SQLGlot, FastAPI, MCP, pytest, uv.

**Spec:** docs/superpowers/specs/2026-08-29-modeled-sql-query-design.md

## Global Constraints

- Add SQLGlot as a production dependency; use its AST and explicit postgres output dialect, never a custom dialect.
- Accept exactly one read-only SELECT/UNION query with non-recursive CTEs and subqueries. Reject physical identifiers, SELECT *, writes, DDL, commands, external sources, table-valued functions, and multiple statements.
- T-Box v4 Links have one binding, two navigation roles, two-sided multiplicity, and no raw condition. Versions 1–3 load only through catalog normalization.
- query_abox accepts {sql, parameters, digest?, include_refs?}. Remove plan_abox_query, its workflows, and every public DSL input; do not maintain a second deployed query path.
- Preserve tenancy, admission, timeouts, row/response budgets, digest, structured errors, and attribution. Tool responses must never reveal physical SQL, source expressions, or connection data.
- The first physical target is PostgreSQL. The input profile is portable SQL syntax, not a multi-database execution promise.
- Make one focused commit after each task. Never stage .playwright-cli/ or generated examples/**/eval-report*.json artifacts.

## File Map

| Paths | Responsibility |
|---|---|
| pyproject.toml, uv.lock | SQLGlot dependency |
| src/oda/tbox/model.py, src/oda/tbox/lint.py | v4 Properties, canonical Links, legacy authoring findings |
| src/oda/abox/modeled_sql/{catalog,profile,validate,rewrite,execute}.py | Catalog, AST policy, validation, physical rewrite, bounded execution |
| src/oda/application/service.py, src/oda/abox/exploration.py, src/oda/context/relate.py | Service, sample exploration, and path discovery use the catalog |
| src/oda/transport/*, src/oda/agent/* | One SQL tool contract across REST, MCP, DemoAgent, and Web |
| examples/*/tbox.yaml, docs, skills, tests | v4 authoring, current guidance, generated contracts, acceptance coverage |

### Task 1: Add SQLGlot and T-Box v4 canonical Link schema

**Files:**

- Modify: pyproject.toml, uv.lock, src/oda/tbox/model.py, src/oda/tbox/lint.py, tests/test_tbox.py, tests/test_tbox_lint.py
- Create: tests/test_tbox_v4.py

**Interfaces:**

- Produces PropertyDef.visibility: Literal["public", "internal"].
- Produces LinkMultiplicity, InverseNavigationDef, DirectLinkBinding, ThroughLinkBinding, and LinkBinding.
- Produces TBox(version=4) Links with multiplicity, binding, and object-form inverse while versions 1–3 keep cardinality, source, and string inverse fields.

- [ ] **Step 1: Write failing T-Box v4 tests**

    def test_v4_link_is_declared_once_with_a_generated_inverse_role() -> None:
        tbox = TBox.model_validate(V4_INVOICE_CUSTOMER)
        link = tbox.object_types["Invoice"].links["customer"]
        assert link.inverse.name == "invoices"
        assert link.binding.direct.pairs[0].source_property == "customer_key"

    def test_v4_rejects_duplicate_inverse_and_unused_internal_property() -> None:
        with pytest.raises(ValidationError, match="duplicate inverse"):
            TBox.model_validate(V4_DUPLICATE_INVERSE)
        with pytest.raises(ValidationError, match="internal.*binding or key"):
            TBox.model_validate(V4_UNUSED_INTERNAL)

- [ ] **Step 2: Run the new tests and verify failure**

Run: uv run --locked pytest tests/test_tbox_v4.py -q

Expected: FAIL because version 4, visibility, multiplicity, and binding are not implemented.

- [ ] **Step 3: Add the models and version-specific validation**

Add sqlglot to production dependencies and refresh uv.lock. Add the following types to src/oda/tbox/model.py:

    PropertyVisibility = Literal["public", "internal"]
    LinkCount = Literal["exactly_one", "zero_or_one", "one_or_many", "zero_or_many"]

    class LinkMultiplicity(BaseModel):
        targets_per_source: LinkCount
        sources_per_target: LinkCount

    class InverseNavigationDef(BaseModel):
        name: str
        description: str
        aliases: list[str] = Field(default_factory=list)

Make PropertyDef.visibility default to public. Extend LinkDef with optional v4 fields rather than changing legacy types. In TBox._check, require the v4 shape for v4, validate typed direct pairs, forbid reciprocal duplicate declarations, and require each internal Property to participate in an Object Type key or direct Link pair. Preserve v1–v3 behavior. Add lint codes link.legacy_source, link.raw_condition, link.duplicate_inverse, and property.unused_internal.

- [ ] **Step 4: Run schema and lint tests**

Run: uv run --locked pytest tests/test_tbox.py tests/test_tbox_v4.py tests/test_tbox_lint.py -q

Expected: PASS; v1–v3 fixtures remain readable and invalid v4 forms fail deterministically.

- [ ] **Step 5: Commit**

    git add pyproject.toml uv.lock src/oda/tbox/model.py src/oda/tbox/lint.py \
      tests/test_tbox.py tests/test_tbox_v4.py tests/test_tbox_lint.py
    git commit -m "feat: add tbox v4 canonical link schema"

### Task 2: Compile a snapshot-pinned semantic catalog

**Files:**

- Create: src/oda/abox/modeled_sql/__init__.py, src/oda/abox/modeled_sql/catalog.py, tests/test_modeled_sql_catalog.py
- Modify: src/oda/context/relate.py, src/oda/context/recall/index.py, tests/test_relate.py, tests/test_recall.py

**Interfaces:**

- Produces compile_semantic_catalog(tbox: TBox, snapshot_hash: str) -> SemanticCatalog.
- Produces SemanticModel, Navigation, and JoinTemplate immutable dataclasses.
- Changes relate_paths(catalog: SemanticCatalog, start: str, goal: str, ...) to use declared and generated inverse roles.

- [ ] **Step 1: Write failing catalog behavior tests**

    def test_catalog_builds_both_navigation_roles(v4_tbox) -> None:
        catalog = compile_semantic_catalog(v4_tbox, "snapshot")
        assert catalog.navigation("Invoice", "customer").target_model == "Customer"
        assert catalog.navigation("Customer", "invoices").is_inverse

    def test_legacy_via_generates_hidden_typed_key(chinook_tbox) -> None:
        catalog = compile_semantic_catalog(chinook_tbox, "snapshot")
        assert "__oda_customer_key" in catalog.model("Invoice").hidden_columns

    def test_raw_condition_is_not_a_modeled_sql_binding(condition_tbox) -> None:
        with pytest.raises(OdaError, match="raw condition"):
            compile_semantic_catalog(condition_tbox, "snapshot")

- [ ] **Step 2: Run catalog tests and verify failure**

Run: uv run --locked pytest tests/test_modeled_sql_catalog.py tests/test_relate.py -q

Expected: FAIL with missing oda.abox.modeled_sql imports.

- [ ] **Step 3: Implement catalog normalization and graph reuse**

Implement this minimum public API:

    class SemanticCatalog:
        def model(self, name: str) -> SemanticModel: ...
        def navigation(self, source_model: str, role: str) -> Navigation: ...
        def join_template(self, source_model: str, role: str) -> JoinTemplate: ...

    @dataclass(frozen=True)
    class JoinTemplate:
        navigation_name: str
        source_model: str
        target_model: str
        kind: Literal["direct", "through"]
        source_keys: tuple[str, ...]
        target_keys: tuple[str, ...]
        bridge_name: str | None = None

For v4, compile one declared Navigation and one generated inverse. For legacy reciprocal Links, require compatible targets, cardinality, and mappings before collapse. Normalize legacy pairs, via, and join_table; use a hidden typed key column for a via FK. Reject condition at catalog build with OdaError("validation_error", ...). Build path adjacency from the catalog. Exclude internal Properties from recall index text and concept-card fields.

- [ ] **Step 4: Run catalog, path, and recall tests**

Run: uv run --locked pytest tests/test_modeled_sql_catalog.py tests/test_relate.py tests/test_recall.py -q

Expected: PASS for v4/legacy direct Links, M:N bridges, composite keys, self Links, repeated target roles, generated inverses, and public-only recall.

- [ ] **Step 5: Commit**

    git add src/oda/abox/modeled_sql/__init__.py src/oda/abox/modeled_sql/catalog.py \
      src/oda/context/relate.py src/oda/context/recall/index.py \
      tests/test_modeled_sql_catalog.py tests/test_relate.py tests/test_recall.py
    git commit -m "feat: compile semantic model and link catalog"

### Task 3: Parse and validate the Modeled SQL read profile

**Files:**

- Create: src/oda/abox/modeled_sql/profile.py, src/oda/abox/modeled_sql/validate.py, tests/test_modeled_sql_validate.py
- Modify: src/oda/errors.py

**Interfaces:**

- Produces parse_and_validate_modeled_sql(sql, parameters, catalog, query_config) -> ValidatedModeledQuery.
- ValidatedModeledQuery carries the SQLGlot AST, output labels, parameter types, outer limit, Model aliases, and validated joins.

- [ ] **Step 1: Write failing profile tests**

    def test_accepts_explicit_aliases_and_typed_parameters(catalog, query_config) -> None:
        query = parse_and_validate_modeled_sql(
            "SELECT i.invoice_id AS invoice_id FROM Invoice AS i "
            "WHERE i.invoice_date >= :from_date LIMIT 20",
            {"from_date": "2026-01-01"}, catalog, query_config,
        )
        assert query.output_labels == ("invoice_id",)

    @pytest.mark.parametrize("sql", [
        "SELECT * FROM Invoice AS i",
        "SELECT i.invoice_id AS invoice_id FROM chinook.invoice AS i",
        "DELETE FROM Invoice",
        "SELECT i.invoice_id AS invoice_id FROM Invoice AS i; SELECT 1",
    ])
    def test_rejects_non_profile_sql(sql, catalog, query_config) -> None:
        with pytest.raises(OdaError, match="Modeled SQL"):
            parse_and_validate_modeled_sql(sql, {}, catalog, query_config)

- [ ] **Step 2: Run the new tests and verify failure**

Run: uv run --locked pytest tests/test_modeled_sql_validate.py -q

Expected: FAIL because the parser/validator API does not exist.

- [ ] **Step 3: Implement AST and semantic validation**

In profile.py, allow only SQLGlot Select, Union, non-recursive With, Subquery, Join, Column, Alias, Literal, Placeholder, Case, Cast, Boolean/comparison nodes, standard scalar functions, standard aggregates, and window nodes. Reject Star, DML/DDL/commands, table functions, and every node outside the exact allowlist.

In validate.py, require sqlglot.parse(sql) to produce one read query. Build lexical scopes for Model aliases, CTE aliases, and nested subqueries. Resolve tables through catalog Models or CTEs and resolve public Properties only through qualified aliases. Require unique explicit projection aliases. Extract named placeholders, reject missing/surplus parameters, type-check comparisons with Pydantic TypeAdapter, and enforce query.max_rows/query.max_offset. Add repair hints for physical identifiers, unknown Models/Properties, syntax, parameters, internal fields, joins, and limits.

- [ ] **Step 4: Run the validation suite**

Run: uv run --locked pytest tests/test_modeled_sql_validate.py -q

Expected: PASS for CTE scoping and normal SQL expressions; deterministic failures for every forbidden form.

- [ ] **Step 5: Commit**

    git add src/oda/abox/modeled_sql/profile.py src/oda/abox/modeled_sql/validate.py \
      src/oda/errors.py tests/test_modeled_sql_validate.py
    git commit -m "feat: validate modeled sql read profile"

### Task 4: Enforce canonical joins, existence semantics, and aggregate grain

**Files:**

- Modify: src/oda/abox/modeled_sql/validate.py, tests/test_modeled_sql_validate.py
- Create: tests/test_modeled_sql_relationships.py

**Interfaces:**

- Adds ValidatedJoin(template, source_alias, target_alias, join_kind) to ValidatedModeledQuery.
- Allows hidden __oda_* columns only in an exact catalog JOIN ... ON template.

- [ ] **Step 1: Write failing relationship tests**

    def test_join_predicate_must_equal_catalog_template(catalog, query_config) -> None:
        sql = ("SELECT i.invoice_id AS invoice_id, c.country AS country "
               "FROM Invoice AS i JOIN Customer AS c "
               "ON i.__oda_customer_key = c.__oda_key")
        parse_and_validate_modeled_sql(sql, {}, catalog, query_config)
        with pytest.raises(OdaError, match="canonical Link"):
            parse_and_validate_modeled_sql(
                sql.replace("i.__oda_customer_key = c.__oda_key", "1 = 1"),
                {}, catalog, query_config,
            )

    def test_root_measure_after_to_many_join_is_rejected(catalog, query_config) -> None:
        sql = ("SELECT SUM(i.total) AS revenue FROM Invoice AS i "
               "JOIN InvoiceLine AS line ON i.__oda_lines_key = line.__oda_invoice_key")
        with pytest.raises(OdaError, match="fan-out"):
            parse_and_validate_modeled_sql(sql, {}, catalog, query_config)

- [ ] **Step 2: Run relationship tests and verify failure**

Run: uv run --locked pytest tests/test_modeled_sql_relationships.py -q

Expected: FAIL because hidden keys are wholly forbidden and no Link/grain checks exist.

- [ ] **Step 3: Implement relationship and grain policy**

Normalize a JOIN ... ON equality conjunction and match it to exactly one JoinTemplate, allowing reversed equality operands but no extra ON predicate. Record the Navigation cardinality. Require a bridge's full two-join template for through Links. Allow correlated EXISTS/NOT EXISTS only when its correlation predicate is canonical. Match self Links and same-target roles by Navigation name, never by shortest path.

Trace aggregate input lineage. Reject a root Model measure after any reachable to-many Navigation unless the query uses COUNT(DISTINCT root_key) or reads a CTE pre-grouped by root key. Allow child measures and safe pre-aggregated CTEs. Link optionality is a relationship fact; explicit LEFT versus INNER joins control root retention.

- [ ] **Step 4: Run Link and aggregation tests**

Run: uv run --locked pytest tests/test_modeled_sql_validate.py tests/test_modeled_sql_relationships.py -q

Expected: PASS for direct/inverse/composite/M:N/self/role joins, NOT EXISTS, child aggregation, and safe CTE aggregation; FAIL for modified joins and root fan-out.

- [ ] **Step 5: Commit**

    git add src/oda/abox/modeled_sql/validate.py tests/test_modeled_sql_validate.py \
      tests/test_modeled_sql_relationships.py
    git commit -m "feat: validate modeled sql links and aggregate grain"

### Task 5: Render generated Models and execute flat bounded results

**Files:**

- Create: src/oda/abox/modeled_sql/rewrite.py, src/oda/abox/modeled_sql/execute.py
- Create: tests/test_modeled_sql_rewrite.py, tests/test_modeled_sql_execute.py

**Interfaces:**

- Produces rewrite_modeled_sql(validated, catalog, dialect="postgres") -> PhysicalQuery.
- Produces ModeledSqlExecutor(engine).execute(physical, parameters, query_config) -> ExecutedModeledQuery.
- Produces execute_modeled_sql(sql, parameters, catalog, engine, query_config) -> ExecutedModeledQuery as the test-only composition helper: parse, validate, rewrite, then execute.

- [ ] **Step 1: Write failing rewrite/executor tests**

    def test_rewrite_uses_physical_mapping_without_returning_it(catalog) -> None:
        physical = rewrite_modeled_sql(VALID_INVOICE_CUSTOMER_QUERY, catalog, dialect="postgres")
        assert "chinook.invoice" in physical.sql
        assert "__oda_customer_key" not in [column.name for column in physical.output_columns]

    def test_executor_returns_flat_explicit_aliases_and_exact_limit(engine, catalog, query_config) -> None:
        result = execute_modeled_sql(
            "SELECT c.country AS country FROM Customer AS c ORDER BY c.customer_id LIMIT 2",
            {}, catalog, engine, query_config,
        )
        assert list(result.items[0]) == ["country"]
        assert result.truncated is True

- [ ] **Step 2: Run rewrite/executor tests and verify failure**

Run: uv run --locked pytest tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py -q

Expected: FAIL with missing rewrite/execution modules.

- [ ] **Step 3: Implement SQLGlot rewrite and physical CTEs**

Render each referenced Model as a quoted CTE with public semantic Properties, __oda_key parts, and only hidden Link keys required by a validated join. Parse trusted T-Box property sources into AST expressions and qualify them against the physical relation. Render with ast.sql(dialect="postgres", identify=True). For direct Links preserve the validated hidden-key equality. For through Links generate an opaque bridge CTE and replace the validated relation use with its two canonical joins. Preserve aliases, CTEs, nested queries, CASE, grouping, and windows. Append internal key projections only for a single non-aggregate root query that supports row-level refs.

- [ ] **Step 4: Implement bounded bound-parameter execution**

Execute only sqlalchemy.text(physical.sql) with the validated parameter map. Wrap the outer query at effective limit plus one, detect row and response-byte truncation, and return flat dictionaries by projection alias. Never accept or return next_cursor. Return row keys only when the rewriter appended stable hidden root keys; aggregates and multi-root results receive a query-level ref.

- [ ] **Step 5: Run rewrite and database coverage**

Run: uv run --locked pytest tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py -q

Expected: PASS for PostgreSQL direct/composite/M:N/self rewrites, named parameters, flat output, row/byte caps, and no physical identifiers in result payloads.

- [ ] **Step 6: Commit**

    git add src/oda/abox/modeled_sql/rewrite.py src/oda/abox/modeled_sql/execute.py \
      tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py
    git commit -m "feat: rewrite and execute modeled sql queries"

### Task 6: Route service, expansion, exploration, and paths through the catalog

**Files:**

- Modify: src/oda/application/service.py, src/oda/abox/exploration.py, src/oda/context/relate.py, src/oda/context/digest.py
- Modify: tests/test_service.py, tests/test_relate.py
- Create: tests/test_modeled_sql_service.py, tests/test_exploration.py

**Interfaces:**

- OdaService.query(sql: str, parameters: dict[str, Any] | None = None, *, digest: bool = True, include_refs: bool = False) -> dict.
- OdaService.expand() includes a sanitized modeled_sql section.
- ExplorationOperations receives a Modeled SQL query callback and imports no legacy compiler.

- [ ] **Step 1: Write failing facade and exploration tests**

    def test_service_returns_query_ref_for_aggregate(service) -> None:
        result = service.query("SELECT SUM(i.total) AS revenue FROM Invoice AS i", {}, include_refs=True)
        assert result["items"][0]["revenue"] > 0
        assert result["ref"]["schema_ver"] == service.snapshot_hash

    def test_expand_exposes_model_not_physical_mapping(service) -> None:
        model = service.expand("Invoice")["concept"]["modeled_sql"]
        assert "customer" in model["links"]
        assert "chinook" not in json.dumps(model).lower()

- [ ] **Step 2: Run facade tests and verify failure**

Run: uv run --locked pytest tests/test_modeled_sql_service.py -q

Expected: FAIL because OdaService.query still validates a DSL dictionary.

- [ ] **Step 3: Replace service wiring**

Compile self._catalog = compile_semantic_catalog(self.tbox, self.snapshot_hash) once in OdaService.__init__. Replace Query, build_query, QueryExecutor, and QueryPlanner imports/fields with Tasks 3–5. Canonicalize validated SQL plus parameter values in _query_fingerprint; emit modeled SQL and trusted physical SQL only to server listeners. Preserve metrics, tracing, admission, digest, and sanitized errors. Serialize model columns, function families, Link templates, and parameter typing in expansion without sources.

Refactor samples, stats, and values into fixed Modeled SQL calls via the service callback. Omit internal fields and preserve existing bounds/response shapes. Pass the catalog to path discovery.

- [ ] **Step 4: Run service, exploration, and path tests**

Run: uv run --locked pytest tests/test_modeled_sql_service.py tests/test_service.py tests/test_exploration.py tests/test_relate.py -q

Expected: PASS with SQL input, sanitized expansion, catalog paths, and all exploration modes implemented through Models.

- [ ] **Step 5: Commit**

    git add src/oda/application/service.py src/oda/abox/exploration.py \
      src/oda/context/relate.py src/oda/context/digest.py \
      tests/test_modeled_sql_service.py tests/test_service.py tests/test_exploration.py tests/test_relate.py
    git commit -m "feat: route abox service through modeled sql"

### Task 7: Switch every public consumer to the SQL contract

**Files:**

- Modify: src/oda/transport/rest/app.py, src/oda/transport/rest/contracts.py, src/oda/transport/mcp.py, src/oda/transport/tool_arguments.py
- Modify: src/oda/agent/prompts.py, src/oda/agent/tool_runner.py, src/oda/agent/trace.py, src/oda/transport/web/app.py, src/oda/transport/web/static/app.js
- Modify: tests/test_api.py, tests/test_mcp.py, tests/test_tool_arguments.py, tests/test_tool_contracts.py, tests/test_demo_agent.py, tests/test_web.py, tests/test_module_compatibility.py

**Interfaces:**

- QueryRequest is {sql: str, parameters: dict[str, Any], digest: bool, include_refs: bool} and has no cursor or nested query.
- The tool registry has eight tools and omits plan_abox_query.

- [ ] **Step 1: Write failing REST/MCP contract tests**

    def test_query_abox_accepts_modeled_sql(client) -> None:
        body = _post(client, "/tools/query_abox", {
            "sql": "SELECT e.employee_id AS employee_id FROM Employee AS e LIMIT 1",
            "parameters": {},
        }).json()
        assert body["ok"] is True

    def test_planner_is_not_public() -> None:
        assert "plan_abox_query" not in {contract.name for contract in TOOL_CONTRACTS}

- [ ] **Step 2: Run transport tests and verify failure**

Run: uv run --locked pytest tests/test_api.py tests/test_mcp.py tests/test_tool_arguments.py tests/test_tool_contracts.py -q

Expected: FAIL because REST expects query: Query and the planner remains registered.

- [ ] **Step 3: Change contracts, prompts, and tool dispatch in one edit**

Replace QueryRequest.query: Query with strict SQL fields. Reject former DSL wrappers in normalize_query_abox_arguments instead of translating them. Remove PlanQueryRequest, REST/MCP planner routes, contract entry, examples, agent dispatch branch, workflow trace enrichment, and planner prompt/UI wording. Make agent guidance prescribe recall → expand → optional paths/samples → Modeled SQL and include only semantic SQL examples. Update module compatibility expectations to import oda.abox.modeled_sql APIs after Task 8.

- [ ] **Step 4: Run all public-consumer tests**

Run: uv run --locked pytest tests/test_api.py tests/test_mcp.py tests/test_tool_arguments.py tests/test_tool_contracts.py tests/test_demo_agent.py tests/test_web.py tests/test_module_compatibility.py -q

Expected: PASS with the same SQL request schema across REST, MCP, DemoAgent, Web, and generated contracts; no planner tool is callable.

- [ ] **Step 5: Commit**

    git add src/oda/transport/rest src/oda/transport/mcp.py src/oda/transport/tool_arguments.py \
      src/oda/agent src/oda/transport/web tests/test_api.py tests/test_mcp.py \
      tests/test_tool_arguments.py tests/test_tool_contracts.py tests/test_demo_agent.py \
      tests/test_web.py tests/test_module_compatibility.py
    git commit -m "feat: expose modeled sql query contract"

### Task 8: Remove the DSL runtime and workflow planner

**Files:**

- Delete: src/oda/abox/query/__init__.py, src/oda/abox/query/dsl.py, src/oda/abox/query/errors.py, src/oda/abox/query/validation.py
- Delete: src/oda/abox/backends/base.py, src/oda/abox/backends/relational/compiler.py, src/oda/abox/backends/relational/executor.py
- Delete: src/oda/context/planning.py, src/oda/application/workflows.py
- Delete: tests/test_query_dsl.py, tests/test_rewrite.py, tests/test_executor.py, tests/test_plan.py, tests/test_workflows.py
- Modify: src/oda/abox/backends/__init__.py, src/oda/abox/backends/relational/__init__.py, src/oda/abox/backends/document/README.md, src/oda/abox/backends/graph/README.md, tests/test_module_compatibility.py

**Interfaces:**

- oda.abox.modeled_sql is the only Oda read query compiler/executor.
- Placeholder document/graph adapters describe future physical renderers of validated Modeled SQL, not DSL compilers.

- [ ] **Step 1: Add a failing removal assertion**

    @pytest.mark.parametrize("module", [
        "oda.abox.query.dsl", "oda.abox.backends.relational.compiler",
        "oda.abox.backends.relational.executor", "oda.context.planning",
        "oda.application.workflows",
    ])
    def test_dsl_runtime_modules_are_removed(module: str) -> None:
        assert importlib.util.find_spec(module) is None

- [ ] **Step 2: Run it and verify failure before deletion**

Run: uv run --locked pytest tests/test_module_compatibility.py::test_dsl_runtime_modules_are_removed -q

Expected: FAIL because each old module still imports.

- [ ] **Step 3: Delete the old execution path and repair imports**

Delete the listed source/tests together. Remove all Query, build_query, QueryPlanner, and QueryWorkflowExecutor imports. Retain Actions, schema-profile, and graph/document placeholders; update their docstrings to refer to future validated Modeled SQL rendering. Keep historical ADRs/specs/plans unchanged. Verify no runtime references remain with:

    rg -n 'abox\.query|build_query|QueryPlanner|QueryWorkflowExecutor|plan_abox_query' src tests

- [ ] **Step 4: Run removal and engine tests**

Run: uv run --locked pytest tests/test_module_compatibility.py tests/test_modeled_sql_catalog.py tests/test_modeled_sql_validate.py tests/test_modeled_sql_relationships.py tests/test_modeled_sql_rewrite.py tests/test_modeled_sql_execute.py -q

Expected: PASS and the rg command produces no runtime source/test references.

- [ ] **Step 5: Commit**

    git add -u src/oda/abox src/oda/application src/oda/context tests
    git add src/oda/abox/backends/__init__.py src/oda/abox/backends/relational/__init__.py \
      src/oda/abox/backends/document/README.md src/oda/abox/backends/graph/README.md \
      tests/test_module_compatibility.py
    git commit -m "refactor: remove abox query dsl runtime"

### Task 9: Migrate real T-Boxes, docs, skills, and release checks

**Files:**

- Modify: examples/chinook/tbox.yaml, examples/chinook/README.md, examples/chinook/questions.md, examples/chinook/eval_demo.py
- Modify: examples/zyb_marketing/tbox.yaml, examples/zyb_marketing/README.md, examples/zyb_marketing/demo_questions.yaml, examples/zyb_marketing/eval-demo.sh
- Modify: tests/test_tbox.py, tests/test_zyb_marketing_tbox.py, tests/test_demo_trace_report.py, tests/test_docs.py, tests/test_ci_contract.py, tests/test_readiness.py
- Modify: README.md, CAPABILITIES.md, CONTEXT.md, docs/SPEC.md, docs/TOOLS.md, docs/CONFIGURATION.md, docs/AUTHORING_TBOX.md, docs/OPERATIONS.md, docs/operations/metrics.md, docs/operations/slo.md
- Modify: skills/oda-abox-analysis/SKILL.md, skills/oda-conversation-context/SKILL.md, skills/oda-ontology-discovery/SKILL.md, docs/generated/tool-contracts.json

**Interfaces:**

- Chinook and ZYB are v4 T-Boxes with no duplicate inverse Links or raw-condition Link mappings.
- Current docs and generated contracts describe eight tools and Modeled SQL only.

- [ ] **Step 1: Write failing real-ontology/document checks**

    def test_chinook_v4_exposes_generated_inverse_navigation() -> None:
        tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)
        catalog = compile_semantic_catalog(tbox, "chinook")
        assert tbox.version == 4
        assert catalog.navigation("Customer", "invoices").is_inverse

    def test_generated_contract_has_sql_and_no_planner() -> None:
        tools = json.loads(Path("docs/generated/tool-contracts.json").read_text())["tools"]
        query = next(tool for tool in tools if tool["name"] == "query_abox")
        assert "sql" in query["input_schema"]["properties"]
        assert "plan_abox_query" not in {tool["name"] for tool in tools}

- [ ] **Step 2: Run the migration checks and verify failure**

Run: uv run --locked pytest tests/test_tbox.py tests/test_zyb_marketing_tbox.py tests/test_docs.py tests/test_tool_contracts.py -q

Expected: FAIL until examples and generated artifacts move to Modeled SQL.

- [ ] **Step 3: Convert examples and current documentation**

For every reciprocal Chinook/ZYB Link, retain one v4 canonical owner, convert its inverse into structured metadata, remove the duplicate target declaration, and add internal binding Properties for direct FK pairs. Preserve business descriptions, mappings, keys, titles, and Actions. Keep playlist_track as a through Link because it has no independent business lifecycle.

Replace live DSL objects with semantic SQL strings and parameter maps in examples, skills, README, SPEC, TOOLS, authoring, operations, and configuration material. Do not rewrite historical plans or ADRs. Regenerate artifacts:

    uv run --locked oda docs sync
    uv run --locked oda docs check

- [ ] **Step 4: Run complete verification**

Run: uv run --locked pytest -q

Expected: PASS. With ODA_REQUIRE_TEST_DB=1, this also exercises PostgreSQL direct/inverse/M:N/aggregate/CTE/safety cases. Then run:

    git diff --check
    rg -n 'from .*abox\.query|build_query|QueryPlanner|QueryWorkflowExecutor|plan_abox_query' src tests
    uv run --locked oda docs check

Expected: no whitespace errors, no runtime references, and synchronized generated docs.

- [ ] **Step 5: Commit**

    git add README.md CAPABILITIES.md CONTEXT.md docs examples skills tests \
      docs/generated/tool-contracts.json
    git commit -m "docs: migrate examples and guidance to modeled sql"

## Plan Self-Review

- **Coverage:** Tasks 1–2 implement v4 Links and legacy normalization. Tasks 3–5 implement SQLGlot policy, relation/grain safety, PostgreSQL rewrite, limits, and attribution. Task 6 switches service/discovery/exploration. Task 7 changes all public consumers. Task 8 deletes the old DSL/planner runtime. Task 9 migrates real ontologies, current docs, skills, artifacts, and end-to-end checks.
- **Scope:** All tasks are sequentially dependent parts of one breaking read-query release; Actions, recall, tenants, and PostgreSQL ownership remain intact.
- **Type consistency:** SemanticCatalog is the only Link graph used by validation, rewriting, service expansion, and path discovery. ValidatedModeledQuery feeds PhysicalQuery, which feeds ModeledSqlExecutor. No task refers to Query after Task 8.
- **Completeness:** Each task names concrete files, interfaces, failing tests, passing test commands, and a focused commit boundary.
