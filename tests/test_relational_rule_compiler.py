"""Relational execution for the narrow, set-only RulePlan optimization."""

from __future__ import annotations

from copy import deepcopy
from datetime import date

import pytest
import sqlalchemy as sa

from oda.errors import OdaError
from oda.rules.compiler import RuleCompiler
from oda.rules.evaluator import RuleBudget, RuleEvaluator
from oda.tbox.model import LinkDef
from oda.tbox.loader import load_tbox
from oda.tbox.rules import RuleDef
from oda.abox.backends.relational.rule_compiler import RelationalRulePlanOptimizer


def _workflow(operator: str, *, subject: str = "Customer") -> RuleDef:
    subject_key = (
        {"customer_id": "customer_id"}
        if subject == "Customer"
        else {"customer_id": "customer_id", "account_id": "account_id"}
    )
    project = list(subject_key.values())
    steps = [
        {
            "id": "first",
            "query": {
                "select": "BalanceSnapshot",
                "where": {"balance_delta": {"$lt": 0}},
                "project": project,
            },
        },
        {
            "id": "second",
            "query": {
                "select": "BalanceSnapshot",
                "where": {"snapshot_date": {"$lte": "2026-08-01"}},
                "project": project,
            },
        },
        {"id": "combined", "combine": {"operator": operator, "inputs": ["first", "second"]}},
    ]
    return RuleDef.model_validate(
        {
            "display_name": f"{operator} rule",
            "description": "Combines two synthetic snapshot queries.",
            "subject": subject,
            "statement": "A synthetic set composition.",
            "uses": {"object_types": ["BalanceSnapshot"]},
            "outcome": {"name": "synthetic_match", "description": "Synthetic match."},
            "implementation": {
                "workflow": {"steps": steps, "result_step": "combined"},
                "result": {
                    "subject_key": subject_key,
                    "scope_bindings": [
                        {"step": step["id"], "subject_key": key, "to_filter": key}
                        for step in steps[:2]
                        for key in subject_key
                    ],
                },
            },
        }
    )


@pytest.fixture()
def relational_tbox():
    tbox = load_tbox("tests/fixtures/tbox_rules.yaml")
    augmented = deepcopy(tbox)
    augmented.rules.update({f"{op.title()}Rule": _workflow(op) for op in ("all_of", "any_of", "exclude")})
    return augmented


@pytest.fixture()
def engine():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "CREATE TABLE balance_snapshots ("
                "snapshot_id TEXT, customer_id TEXT, account_id TEXT, "
                "snapshot_date DATE, balance NUMERIC, balance_delta NUMERIC)"
            )
        )
        connection.execute(
            sa.text(
                "INSERT INTO balance_snapshots VALUES "
                "('s1', 'c-1', 'a-1', '2026-08-01', 1, -1), "
                "('s2', 'c-2', 'a-2', '2026-08-02', 1, -1), "
                "('s3', 'c-3', 'a-3', '2026-08-01', 1, 1)"
            )
        )
    yield engine
    engine.dispose()


@pytest.mark.parametrize(
    ("operator", "expected"),
    [("all_of", ["c-1"]), ("any_of", ["c-1", "c-2", "c-3"]), ("exclude", ["c-2"])],
)
def test_set_rule_native_execution_matches_fallback_records(
    relational_tbox, engine, operator, expected
) -> None:
    name = f"{operator.title()}Rule"
    plan = RuleCompiler(relational_tbox).compile(name, {})
    optimizer = RelationalRulePlanOptimizer(relational_tbox, engine)
    first = [{"customer_id": "c-1"}, {"customer_id": "c-2"}]
    second = [{"customer_id": "c-1"}, {"customer_id": "c-3"}]

    # A fresh runner is deliberately separate from the native path: this
    # proves the observable Rule result, not optimizer internals.
    pages = [first, second]

    def fallback_pages(_: dict, **__: object) -> dict:
        return {
            "items": deepcopy(pages.pop(0)),
            "truncated": False,
            "next_cursor": None,
        }

    fallback_result = RuleEvaluator(relational_tbox, "snapshot", fallback_pages).evaluate(
        name, {}, include_evidence=False
    )
    native_result = RuleEvaluator(
        relational_tbox,
        "snapshot",
        lambda *_args, **_kwargs: pytest.fail("supported plans must not call fallback"),
        optimizer=optimizer,
    ).evaluate(name, {}, include_evidence=False)

    assert optimizer.supports(plan, include_evidence=False) is True
    assert native_result == fallback_result
    assert [match["subject"]["customer_id"] for match in native_result["matches"]] == expected
    assert all(match["values"] == {} for match in native_result["matches"])


def test_reused_query_step_in_nested_set_plan_matches_fallback(relational_tbox, engine) -> None:
    raw = _workflow("all_of").model_dump(mode="python")
    raw["implementation"]["workflow"]["steps"] = raw["implementation"]["workflow"]["steps"][:2]
    raw["implementation"]["workflow"]["steps"].extend(
        [
            {
                "id": "matching_both",
                "combine": {"operator": "all_of", "inputs": ["first", "second"]},
            },
            {
                "id": "only_first",
                "combine": {"operator": "exclude", "inputs": ["first", "second"]},
            },
            {
                "id": "combined",
                "combine": {
                    "operator": "any_of",
                    "inputs": ["matching_both", "only_first"],
                },
            },
        ]
    )
    raw["implementation"]["workflow"]["result_step"] = "combined"
    relational_tbox.rules["ReusedQueryRule"] = RuleDef.model_validate(raw)
    plan = RuleCompiler(relational_tbox).compile("ReusedQueryRule", {})
    expected_pages = [
        [{"customer_id": "c-1"}, {"customer_id": "c-2"}],
        [{"customer_id": "c-1"}, {"customer_id": "c-3"}],
    ]

    def runner(pages: list[list[dict]]) -> callable:
        def fallback(_: dict, **__: object) -> dict:
            return {
                "items": deepcopy(pages.pop(0)),
                "truncated": False,
                "next_cursor": None,
            }

        return fallback

    fallback_result = RuleEvaluator(relational_tbox, "snapshot", runner(deepcopy(expected_pages))).evaluate(
        "ReusedQueryRule", {}, include_evidence=False
    )
    optimized_pages = deepcopy(expected_pages)
    native_result = RuleEvaluator(
        relational_tbox,
        "snapshot",
        runner(optimized_pages),
        optimizer=RelationalRulePlanOptimizer(relational_tbox, engine),
    ).evaluate("ReusedQueryRule", {}, include_evidence=False)

    assert RelationalRulePlanOptimizer(relational_tbox, engine).supports(
        plan, include_evidence=False
    ) is False
    assert native_result == fallback_result
    assert optimized_pages == []
    assert [match["subject"]["customer_id"] for match in native_result["matches"]] == [
        "c-1",
        "c-2",
    ]


def test_optimizer_rejects_deferred_traverses_before_database_execution(
    relational_tbox, engine
) -> None:
    relational_tbox.object_types["Customer"].links["snapshots"] = LinkDef.model_validate(
        {
            "target": "BalanceSnapshot",
            "cardinality": "1:N",
            "source": {"via": "customer_id"},
            "description": "Synthetic deferred snapshots.",
        }
    )
    raw = _workflow("all_of").model_dump(mode="python")
    raw["uses"] = {"object_types": ["Customer"], "rules": []}
    for step in raw["implementation"]["workflow"]["steps"][:2]:
        step["query"] = {
            "select": "Customer",
            "where": {},
            "project": ["customer_id"],
            "traverse": [{"link": "snapshots", "project": ["snapshot_id"]}],
        }
    relational_tbox.rules["DeferredTraverseRule"] = RuleDef.model_validate(raw)
    plan = RuleCompiler(relational_tbox).compile("DeferredTraverseRule", {})

    assert RelationalRulePlanOptimizer(relational_tbox, engine).supports(
        plan, include_evidence=False
    ) is False


def test_optimizer_rejects_composite_subject_dependencies_deferred_traverses_and_evidence(
    relational_tbox, engine
) -> None:
    optimizer = RelationalRulePlanOptimizer(relational_tbox, engine)
    composite = _workflow("all_of", subject="CustomerAccount")
    relational_tbox.rules["CompositeSubject"] = composite
    composite_plan = RuleCompiler(relational_tbox).compile("CompositeSubject", {})
    assert optimizer.supports(composite_plan, include_evidence=False) is False

    dependency = deepcopy(relational_tbox.rules["All_OfRule"])
    raw = dependency.model_dump(mode="python")
    raw["uses"] = {"object_types": [], "rules": ["CustomerBalanceDecline"]}
    raw["implementation"]["workflow"]["steps"] = [
        {"id": "child", "rule": "CustomerBalanceDecline", "inputs": {"as_of": "2026-08-01"}}
    ]
    raw["implementation"]["workflow"]["result_step"] = "child"
    raw["implementation"]["result"]["scope_bindings"] = []
    relational_tbox.rules["DependencyRule"] = RuleDef.model_validate(raw)
    dependency_plan = RuleCompiler(relational_tbox).compile("DependencyRule", {})
    assert optimizer.supports(dependency_plan, include_evidence=False) is False

    plan = RuleCompiler(relational_tbox).compile("All_OfRule", {})
    assert optimizer.supports(plan, include_evidence=True) is False


def test_evaluator_uses_fallback_when_optimizer_is_unsupported(relational_tbox, engine) -> None:
    relational_tbox.rules["CompositeSubject"] = _workflow("all_of", subject="CustomerAccount")
    calls: list[dict] = []

    def fallback(query: dict, **_: object) -> dict:
        calls.append(query)
        return {"items": [], "truncated": False, "next_cursor": None}

    evaluator = RuleEvaluator(
        relational_tbox,
        "snapshot",
        fallback,
        optimizer=RelationalRulePlanOptimizer(relational_tbox, engine),
    )
    result = evaluator.evaluate("CompositeSubject", {}, include_evidence=False)

    assert result["matches"] == []
    assert len(calls) == 2


def test_native_budget_overflow_fails_closed(relational_tbox, engine) -> None:
    plan = RuleCompiler(relational_tbox).compile("Any_OfRule", {})
    with pytest.raises(OdaError) as exc:
        RelationalRulePlanOptimizer(relational_tbox, engine).execute(plan, RuleBudget(maximum=1))
    assert exc.value.code == "rule_evaluation_incomplete"


def test_native_execution_counts_every_intermediate_plan_node(relational_tbox, engine) -> None:
    plan = RuleCompiler(relational_tbox).compile("All_OfRule", {})

    with pytest.raises(OdaError) as exc:
        RelationalRulePlanOptimizer(relational_tbox, engine).execute(plan, RuleBudget(maximum=2))

    assert exc.value.code == "rule_evaluation_incomplete"


def test_native_node_budget_uses_bounded_probes_not_full_counts(relational_tbox, engine) -> None:
    statements: list[str] = []

    def capture_sql(_connection, _cursor, statement, _parameters, _context, _executemany):
        statements.append(statement.lower())

    sa.event.listen(engine, "before_cursor_execute", capture_sql)
    try:
        plan = RuleCompiler(relational_tbox).compile("All_OfRule", {})
        with pytest.raises(OdaError):
            RelationalRulePlanOptimizer(relational_tbox, engine).execute(
                plan, RuleBudget(maximum=2)
            )
    finally:
        sa.event.remove(engine, "before_cursor_execute", capture_sql)

    assert any("limit" in statement for statement in statements)
    assert not any("count(" in statement for statement in statements)
