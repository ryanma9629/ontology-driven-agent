# T-Box Grounded Modeled SQL Authoring

> **Execution rule:** Implement in the listed order with a red-green test cycle
> for each behaviour.  The T-Box remains the only schema artifact; do not add
> authoring cards, a DSL, or a persistent semantic IR.

## Goal

Make direct natural-language-to-Modeled-SQL use reliable without exposing
generated internal Link keys or maintaining model-specific SQL templates.

The resulting path is:

```
T-Box -> Modeled SQL -> SQLGlot validate/rewrite -> physical SQL
```

The agent learns only the global Modeled SQL language rules.  It discovers
model-specific names, properties, and Links from the canonical T-Box response.

## Scope and invariants

- Public query input stays a single read-only Modeled SQL string plus parameters.
- `get_ontology_entity` returns only the semantic object-type definition; it
  must not return generated hidden-key join fragments or a second schema.
- A Model-to-Model join names the T-Box Link, e.g.
  `JOIN Customer AS customer ON invoice.customer = customer`.
- The compiler, not the caller, expands that Link to internal key equalities.
- Model-to-Derived Relation joins remain rejected.  Derived-to-Derived joins
  remain direct compatible-output-column equalities only.
- Internal `__oda_*` keys never appear in public Modeled SQL, prompts, tool
  outputs, errors, or documentation.

## Task 1: Semantic Link join syntax

**Files:**
- Modify: `src/oda/abox/modeled_sql/validate.py`
- Modify: `src/oda/abox/modeled_sql/rewrite.py`
- Modify: `src/oda/abox/exploration.py`
- Modify: `tests/test_modeled_sql_relationships.py`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_exploration.py`

1. Write failing tests for a direct Model join using `source.link = target_alias`.
2. Write failing tests that reject an unknown Link, a Link pointing at a different
   target alias, a non-Link property in that position, and legacy `__oda_*` join
   syntax.
3. Implement validation that resolves the Link against the source Model and
   target alias, records its generated internal equality only in the validated
   compiler state, and gives the original Link expression type-safe semantics.
4. Implement rewrite expansion from the validated Link relation to hidden keys;
   no internal key names are taken from agent text.
5. Remove `concept.modeled_sql` and its link/key fragments from exploration
   output.  Retain `links` and `incoming_links`, which are direct T-Box facts.
6. Run the focused tests and then the complete Modeled SQL test set.

## Task 2: Bounded SQL ergonomics

**Files:**
- Modify: `src/oda/abox/modeled_sql/validate.py`
- Modify: `tests/test_modeled_sql_validate.py`

1. Write a failing test accepting `EXISTS (SELECT 1 FROM ... WHERE ...)` and a
   failing test proving top-level or ordinary nested projections still require
   an `AS` alias.
2. Permit the unaliased numeric literal only when the Select is directly owned
   by `EXISTS` or `NOT EXISTS`.
3. Run the focused validation tests plus the whole Modeled SQL suite.

## Task 3: Structured repair protocol

**Files:**
- Modify: `src/oda/abox/modeled_sql/validate.py`
- Modify: `src/oda/errors.py` only if a shared helper makes propagation clearer
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `tests/test_modeled_sql_validate.py`
- Modify: `tests/test_api.py`
- Modify: `tests/test_tool_contracts.py`

1. Write failing assertions on `OdaError.details["repair_class"]` for at least:
   missing projection alias, non-public/unknown property, internal key text,
   invalid canonical Link, and unsupported Derived Relation shape.
2. Centralize construction of safe validation details.  Details may contain a
   finite repair class, never physical mappings, row values, or hidden keys.
3. Ensure REST/MCP envelopes preserve the details exactly.
4. Update the public tool contract so agents are instructed to inspect
   `error.details.repair_class` and re-read T-Box facts before retrying.
5. Run focused validator and transport tests.

## Task 4: T-Box-only agent workflow and global documentation

**Files:**
- Modify: `src/oda/agent/prompts.py`
- Modify: `src/oda/transport/rest/contracts.py`
- Modify: `docs/SPEC.md`
- Modify: `docs/MODELED_SQL_RECIPES.md`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_docs.py`
- Modify: `tests/test_tool_contracts.py`

1. Write failing prompt/contract tests asserting the semantic Link join form,
   structured repair detail, `NOT EXISTS`, and T-Box discovery workflow.
2. Replace references to generated join fragments and `__oda_*` keys with the
   global Link join grammar.
3. Keep the documentation schema-independent: aggregation, aliases, CTEs,
   `NOT EXISTS`, temporal functions, Link joins, and Derived Relations only.
4. Synchronize generated tool-contract artifacts and run documentation checks.

## Task 5: Evidence-aware turn-budget outcomes

**Files:**
- Modify: `src/oda/agent/tool_runner.py`
- Modify: `src/oda/agent/conversation.py` if additional outcome metadata is needed
- Modify: `examples/chinook/eval_demo.py`
- Modify: `tests/test_demo_agent.py`
- Modify: `tests/test_demo_trace_report.py`
- Modify: `tests/test_chinook_objective_questions.py`

1. Write a failing agent-loop test showing a tool-budget final answer is marked
   `answer_after_turn_budget`, not `wound_down`.
2. Preserve `wound_down` for a forced final response with no successful evidence.
3. Treat `answer_after_turn_budget` as recovered for failure traces but report
   it separately as a completion risk in the Chinook summary.
4. Add deterministic trace-report tests for the new outcome and risk summary.
5. Run focused agent/evaluation tests.

## Task 6: Verification and review

1. Run `git diff --check`.
2. Run the full relevant test command:

   ```bash
   uv run pytest \
     tests/test_modeled_sql_validate.py \
     tests/test_modeled_sql_relationships.py \
     tests/test_modeled_sql_rewrite.py \
     tests/test_modeled_sql_execute.py \
     tests/test_modeled_sql_service.py \
     tests/test_exploration.py \
     tests/test_api.py \
     tests/test_tool_contracts.py \
     tests/test_demo_agent.py \
     tests/test_demo_trace_report.py \
     tests/test_chinook_objective_questions.py -q
   ```

3. Run strict T-Box and documentation contract verification.
4. Do not run a billable live-model evaluation or push without explicit user
   authorization.  Summarize deterministic results and request authorization
   for the 30-question external evaluation separately.
