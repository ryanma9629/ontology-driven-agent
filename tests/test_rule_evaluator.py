"""Deterministic evaluation tests for executable Rules."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Mapping
from copy import deepcopy
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from oda.abox.query.dsl import Query
from oda.abox.query.validation import validate_query_semantics
from oda.context.recall import tbox_hash
from oda.errors import OdaError
from oda.rules.evaluator import RuleEvaluator, RuleStepResult
from oda.tbox.loader import load_tbox
from oda.tbox.rules import RuleDef


FIXTURE = Path(__file__).parent / "fixtures" / "tbox_rules.yaml"


class RowQueryRunner:
    """A deterministic in-memory boundary double for query_ontology."""

    def __init__(
        self,
        rows: list[dict[str, Any]],
        *,
        truncated: bool = False,
        response_ref: dict[str, Any] | None = None,
    ) -> None:
        self.rows = rows
        self.truncated = truncated
        self.response_ref = response_ref
        self.queries: list[dict[str, Any]] = []

    def __call__(
        self,
        query: dict[str, Any],
        cursor: str | None = None,
        *,
        include_refs: bool,
    ) -> dict[str, Any]:
        assert include_refs is True
        self.queries.append(deepcopy(query))
        selected = [row for row in self.rows if self._matches_scope(row, query["where"])]
        response: dict[str, Any] = {
            "items": deepcopy(selected),
            "truncated": self.truncated,
            "next_cursor": "query-page-2" if self.truncated else None,
        }
        if self.response_ref is not None:
            response["ref"] = deepcopy(self.response_ref)
        return response

    @staticmethod
    def _matches_scope(row: Mapping[str, Any], where: Mapping[str, Any]) -> bool:
        for path in ("customer_id", "account_id"):
            if path not in where:
                continue
            condition = where[path]
            if isinstance(condition, dict) and "$in" in condition:
                if not any(
                    RowQueryRunner._same(row.get(path), candidate)
                    for candidate in condition["$in"]
                ):
                    return False
            elif not RowQueryRunner._same(row.get(path), condition):
                return False
        return True

    @staticmethod
    def _same(left: Any, right: Any) -> bool:
        return left == right or str(left) == str(right)


class RevalidatingQueryRunner(RowQueryRunner):
    """Exercise the same Query parsing/semantic boundary as OdaService.query."""

    def __init__(self, tbox, rows: list[dict[str, Any]]) -> None:
        super().__init__(rows)
        self.tbox = tbox

    def __call__(
        self,
        query: dict[str, Any],
        cursor: str | None = None,
        *,
        include_refs: bool,
    ) -> dict[str, Any]:
        parsed = Query.model_validate(query)
        validate_query_semantics(self.tbox, parsed)
        return super().__call__(query, cursor, include_refs=include_refs)


@pytest.fixture(scope="module")
def tbox():
    return load_tbox(FIXTURE)


def evaluator(tbox, runner: RowQueryRunner) -> RuleEvaluator:
    return RuleEvaluator(tbox, tbox_hash(tbox), runner)


def _row(customer_id: str, **values: Any) -> dict[str, Any]:
    return {
        "customer_id": customer_id,
        "snapshot_date": "2026-08-01",
        "balance": "75.00",
        "balance_delta": "-25.00",
        "ref": {"fingerprint": "query-fp", "schema_ver": "snapshot", "row_key": customer_id},
        **values,
    }


class ScriptedQueryRunner:
    """Return literal response pages in invocation order."""

    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[tuple[dict[str, Any], str | None]] = []

    def __call__(
        self,
        query: dict[str, Any],
        cursor: str | None = None,
        *,
        include_refs: bool,
    ) -> dict[str, Any]:
        assert include_refs is True
        self.calls.append((deepcopy(query), cursor))
        if not self.responses:
            raise AssertionError("unexpected query invocation")
        return deepcopy(self.responses.pop(0))


def _response(
    *rows: dict[str, Any],
    truncated: bool = False,
    next_cursor: str | None = None,
) -> dict[str, Any]:
    return {
        "items": list(rows),
        "truncated": truncated,
        "next_cursor": next_cursor,
        "truncation_reasons": ["row_limit"] if truncated else [],
    }


def _rule_row(customer_id: str, ref: str) -> dict[str, Any]:
    return {
        "customer_id": customer_id,
        "balance_delta": "-1.00",
        "ref": {"fingerprint": ref, "row_key": customer_id},
    }


def _query_rule(
    display_name: str,
    *,
    inputs: dict[str, Any] | None = None,
) -> RuleDef:
    return RuleDef.model_validate(
        {
            "display_name": display_name,
            "description": f"{display_name} query rule.",
            "subject": "Customer",
            "statement": f"{display_name} matches selected customers.",
            "uses": {"object_types": ["BalanceSnapshot"]},
            "inputs": inputs or {},
            "outcome": {
                "name": display_name.lower().replace(" ", "_"),
                "description": f"{display_name} matched.",
            },
            "implementation": {
                "query": {
                    "select": "BalanceSnapshot",
                    "where": (
                        {"snapshot_date": {"$lte": {"$input": "as_of"}}}
                        if inputs
                        else {"balance_delta": {"$lt": 0}}
                    ),
                    "project": ["customer_id", "balance_delta"],
                },
                "result": {
                    "subject_key": {"customer_id": "customer_id"},
                    "scope_bindings": {"customer_id": "customer_id"},
                },
            },
        }
    )


def _workflow_rule(
    display_name: str,
    steps: list[dict[str, Any]],
    *,
    result_step: str,
    assessed_step: str | None = None,
    dependencies: list[str] | None = None,
    inputs: dict[str, Any] | None = None,
) -> RuleDef:
    scope_bindings = [
        {
            "step": step["id"],
            "subject_key": "customer_id",
            "to_filter": "customer_id",
        }
        for step in steps
        if "query" in step
    ]
    return RuleDef.model_validate(
        {
            "display_name": display_name,
            "description": f"{display_name} workflow rule.",
            "subject": "Customer",
            "statement": f"{display_name} composes deterministic steps.",
            "uses": {
                "object_types": ["BalanceSnapshot"]
                if any("query" in step for step in steps)
                else [],
                "rules": dependencies or [],
            },
            "inputs": inputs or {},
            "outcome": {
                "name": display_name.lower().replace(" ", "_"),
                "description": f"{display_name} matched.",
            },
            "implementation": {
                "workflow": {
                    "steps": steps,
                    "result_step": result_step,
                    "assessed_step": assessed_step,
                },
                "result": {
                    "subject_key": {"customer_id": "customer_id"},
                    "scope_bindings": scope_bindings,
                },
            },
        }
    )


def _with_rules(tbox, rules: dict[str, RuleDef]):
    augmented = deepcopy(tbox)
    augmented.rules.update(rules)
    return augmented


def _query_step(step_id: str) -> dict[str, Any]:
    return {
        "id": step_id,
        "query": {
            "select": "BalanceSnapshot",
            "where": {"balance_delta": {"$lt": 0}},
            "project": ["customer_id", "balance_delta"],
        },
    }


def test_semantic_only_rule_fails_explicitly(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([])).evaluate("CustomerNeedsReview", {})

    assert exc.value.code == "rule_not_executable"


@pytest.mark.parametrize(
    ("inputs", "code"),
    [({}, "rule_input_missing"), ({"as_of": "not-a-date"}, "rule_input_invalid")],
)
def test_invalid_rule_inputs_use_rule_specific_errors(tbox, inputs, code) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([])).evaluate("CustomerBalanceDecline", inputs)

    assert exc.value.code == code


def test_decimal_inputs_and_constants_remain_typed_at_query_boundary(tbox) -> None:
    runner = RevalidatingQueryRunner(tbox, [_row("c-1")])

    evaluator(tbox, runner).evaluate(
        "DecimalBalanceDecline", {"maximum_delta": "-1.25"}
    )

    assert runner.queries[0]["where"] == {
        "balance": {"$gte": Decimal("1.25")},
        "balance_delta": {"$lte": Decimal("-1.25")},
    }


def test_matching_row_returns_values_evidence_snapshot_and_stable_fingerprint(tbox) -> None:
    runner = RowQueryRunner([_row("c-2")])
    subject = {"customer_id": "c-2"}

    first = evaluator(tbox, runner).evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}, subjects=[subject]
    )
    second = evaluator(tbox, runner).evaluate(
        "CustomerBalanceDecline",
        {"as_of": "2026-08-25"},
        subjects=[subject],
        include_evidence=False,
        limit=1,
    )

    assert first["rule"] == "CustomerBalanceDecline"
    assert first["snapshot_hash"] == tbox_hash(tbox)
    assert first["inputs"] == {"as_of": "2026-08-25"}
    assert first["outcome"] == {
        "name": "balance_declined",
        "description": "Customer balance declined.",
    }
    assert first["subject_key"] == ["customer_id"]
    assert first["evaluation_fingerprint"] == second["evaluation_fingerprint"]
    assert first["decisions"] == [
        {
            "subject": subject,
            "state": "matched",
            "values": {
                "customer_id": "c-2",
                "snapshot_date": "2026-08-01",
                "balance": "75.00",
                "balance_delta": "-25.00",
            },
            "evidence": [
                {
                    "step": "result",
                    "ref": {
                        "fingerprint": "query-fp",
                        "schema_ver": "snapshot",
                        "row_key": "c-2",
                    },
                }
            ],
        }
    ]
    assert "evidence" not in second["decisions"][0]


def test_aggregate_level_ref_is_attached_when_items_have_no_ref(tbox) -> None:
    runner = RowQueryRunner(
        [{"customer_id": "c-1", "balance_delta": "-10.00"}],
        response_ref={"fingerprint": "aggregate-fp", "schema_ver": "snapshot"},
    )

    result = evaluator(tbox, runner).evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}
    )

    assert result["matches"][0]["evidence"] == [
        {
            "step": "result",
            "ref": {"fingerprint": "aggregate-fp", "schema_ver": "snapshot"},
        }
    ]


def test_dotted_result_binding_resolves_nested_executor_rows(tbox) -> None:
    runner = RowQueryRunner(
        [
            {
                "balance_delta": "-10.00",
                "customer": {"customer_id": "c-1"},
                "ref": {"fingerprint": "query-fp", "row_key": "snapshot-1"},
            }
        ]
    )

    result = evaluator(tbox, runner).evaluate("DottedCustomerBalanceDecline", {})

    assert result["matches"][0]["subject"] == {"customer_id": "c-1"}


def test_result_subject_keys_are_normalized_to_subject_key_types(tbox) -> None:
    customer_id = "12345678-1234-5678-1234-567812345678"
    runner = RowQueryRunner(
        [
            {
                "customer_id": customer_id,
                "balance_delta": "-10.00",
                "ref": {"fingerprint": "query-fp", "row_key": "snapshot-1"},
            }
        ]
    )

    result = evaluator(tbox, runner).evaluate(
        "UuidCustomerBalanceDecline",
        {},
        subjects=[{"customer_id": UUID(customer_id)}],
    )

    assert result["decisions"][0]["state"] == "matched"
    assert result["decisions"][0]["subject"] == {"customer_id": customer_id}
    assert runner.queries[0]["where"]["customer_id"] == {
        "$in": [UUID(customer_id)]
    }


def test_duplicate_subject_rows_choose_stable_values_and_evidence(tbox) -> None:
    first_row = _row("c-1", balance="50.00")
    first_row["ref"]["row_key"] = "snapshot-1"
    second_row = _row("c-1", balance="75.00")
    second_row["ref"]["row_key"] = "snapshot-2"

    forward = evaluator(tbox, RowQueryRunner([first_row, second_row])).evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}
    )
    reversed_result = evaluator(
        tbox, RowQueryRunner([second_row, first_row])
    ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"})

    assert forward["matches"] == reversed_result["matches"]
    assert forward["matches"][0]["values"]["balance"] == "50.00"
    assert forward["matches"][0]["evidence"][0]["ref"]["row_key"] == "snapshot-1"


def test_scoped_decisions_preserve_order_and_absence_is_indeterminate(tbox) -> None:
    runner = RowQueryRunner([_row("c-2")])
    subjects = [{"customer_id": "c-3"}, {"customer_id": "c-2"}]

    result = evaluator(tbox, runner).evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}, subjects=subjects
    )

    assert [decision["subject"] for decision in result["decisions"]] == subjects
    assert [decision["state"] for decision in result["decisions"]] == [
        "indeterminate",
        "matched",
    ]
    assert result["decisions"][0]["values"] == {}
    assert runner.queries[0]["where"]["customer_id"] == {"$in": ["c-3", "c-2"]}


def test_composite_scope_executes_one_bounded_query_per_subject(tbox) -> None:
    runner = RowQueryRunner(
        [
            _row("c-1", account_id="a-1"),
            _row("c-1", account_id="a-2"),
            _row("c-2", account_id="a-1"),
        ]
    )
    subjects = [
        {"customer_id": "c-1", "account_id": "a-1"},
        {"customer_id": "c-2", "account_id": "a-2"},
    ]

    result = evaluator(tbox, runner).evaluate(
        "CustomerAccountBalanceDecline",
        {"as_of": "2026-08-25"},
        subjects=subjects,
    )

    assert [decision["state"] for decision in result["decisions"]] == [
        "matched",
        "indeterminate",
    ]
    assert len(runner.queries) == 2
    assert [query["where"] for query in runner.queries] == [
        {
            "snapshot_date": {"$lte": date(2026, 8, 25)},
            "balance_delta": {"$lt": 0},
            "customer_id": "c-1",
            "account_id": "a-1",
        },
        {
            "snapshot_date": {"$lte": date(2026, 8, 25)},
            "balance_delta": {"$lt": 0},
            "customer_id": "c-2",
            "account_id": "a-2",
        },
    ]


@pytest.mark.parametrize(
    "subjects",
    [
        [{"customer_id": "c-1", "extra": "x"}],
        [{}],
        [{"account_id": "a-1"}],
    ],
)
def test_incomplete_or_unknown_subject_keys_are_rejected(tbox, subjects) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([])).evaluate(
            "CustomerBalanceDecline", {"as_of": "2026-08-25"}, subjects=subjects
        )

    assert exc.value.code == "rule_scope_invalid"


def test_callers_cannot_scope_through_undeclared_query_paths(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([])).evaluate(
            "UnscopedBalanceDecline",
            {"as_of": "2026-08-25"},
            subjects=[{"customer_id": "c-1"}],
        )

    assert exc.value.code == "rule_scope_invalid"


def test_authored_where_scope_collision_is_rejected(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([])).evaluate(
            "ConflictedBalanceDecline", {}, subjects=[{"customer_id": "c-1"}]
        )

    assert exc.value.code == "rule_scope_invalid"


def test_unscoped_cursors_are_url_safe_stable_and_page_sorted_subjects(tbox) -> None:
    runner = RowQueryRunner([_row("c-3"), _row("c-1"), _row("c-2")])
    rule_evaluator = evaluator(tbox, runner)

    first = rule_evaluator.evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}, limit=1
    )
    repeated = rule_evaluator.evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}, limit=1
    )
    second = rule_evaluator.evaluate(
        "CustomerBalanceDecline",
        {"as_of": "2026-08-25"},
        limit=1,
        cursor=first["next_cursor"],
    )

    assert first["matches"][0]["subject"] == {"customer_id": "c-1"}
    assert second["matches"][0]["subject"] == {"customer_id": "c-2"}
    assert first["next_cursor"] == repeated["next_cursor"]
    assert all(character.isalnum() or character in "-_" for character in first["next_cursor"])
    payload = json.loads(
        base64.urlsafe_b64decode(first["next_cursor"] + "=" * (-len(first["next_cursor"]) % 4))
    )
    assert payload == {
        "version": 1,
        "fingerprint": first["evaluation_fingerprint"],
        "offset": 1,
    }


def test_malformed_and_cross_evaluation_cursors_are_rejected(tbox) -> None:
    rule_evaluator = evaluator(tbox, RowQueryRunner([_row("c-1"), _row("c-2")]))
    first = rule_evaluator.evaluate(
        "CustomerBalanceDecline", {"as_of": "2026-08-25"}, limit=1
    )

    for cursor, inputs in [
        ("not-a-rule-cursor", {"as_of": "2026-08-25"}),
        (first["next_cursor"], {"as_of": "2026-08-24"}),
    ]:
        with pytest.raises(OdaError) as exc:
            rule_evaluator.evaluate("CustomerBalanceDecline", inputs, cursor=cursor, limit=1)
        assert exc.value.code == "rule_scope_invalid"


def test_truncated_query_result_fails_closed(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        evaluator(tbox, RowQueryRunner([_row("c-1")], truncated=True)).evaluate(
            "CustomerBalanceDecline", {"as_of": "2026-08-25"}
        )

    assert exc.value.code == "rule_evaluation_incomplete"


def test_optimizer_is_not_called_when_evidence_is_requested(tbox) -> None:
    class UnsupportedWhenEvidence:
        name = "test"

        def __init__(self) -> None:
            self.calls = 0

        def supports(self, plan, *, include_evidence: bool) -> bool:
            self.calls += 1
            return not include_evidence

        def execute(self, plan, budget):
            raise AssertionError("evidence requests must use the fallback evaluator")

    optimizer = UnsupportedWhenEvidence()
    result = RuleEvaluator(
        tbox,
        tbox_hash(tbox),
        RowQueryRunner([_row("c-1")]),
        optimizer=optimizer,
    ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"})

    assert result["matches"][0]["subject"] == {"customer_id": "c-1"}
    assert optimizer.calls == 0


@pytest.mark.parametrize(
    ("operator", "expected_subjects"),
    [
        ("all_of", ["c-2"]),
        ("any_of", ["c-1", "c-2", "c-3"]),
        ("exclude", ["c-1"]),
    ],
)
def test_set_workflows_compose_subject_membership(
    tbox, operator, expected_subjects
) -> None:
    composite = _workflow_rule(
        "Composite rule",
        [
            _query_step("first"),
            _query_step("second"),
            {
                "id": "combined",
                "combine": {"operator": operator, "inputs": ["first", "second"]},
            },
        ],
        result_step="combined",
    )
    augmented = _with_rules(tbox, {"CompositeRule": composite})
    runner = ScriptedQueryRunner(
        [
            _response(_rule_row("c-1", "first-1"), _rule_row("c-2", "first-2")),
            _response(_rule_row("c-2", "second-2"), _rule_row("c-3", "second-3")),
        ]
    )

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "CompositeRule", {}
    )

    assert [match["subject"]["customer_id"] for match in result["matches"]] == (
        expected_subjects
    )
    assert all(match["values"] == {} for match in result["matches"])


def test_nested_rule_dependencies_bind_inputs_and_inherit_subject_scope(tbox) -> None:
    date_input = {"type": "date", "description": "Assessment date."}
    leaf = _query_rule("Leaf rule", inputs={"as_of": date_input})
    middle = _workflow_rule(
        "Middle rule",
        [
            {
                "id": "leaf",
                "rule": "LeafRule",
                "inputs": {"as_of": {"$input": "cutoff"}},
            }
        ],
        result_step="leaf",
        dependencies=["LeafRule"],
        inputs={"cutoff": date_input},
    )
    top = _workflow_rule(
        "Top rule",
        [
            {
                "id": "middle",
                "rule": "MiddleRule",
                "inputs": {"cutoff": {"$input": "as_of"}},
            }
        ],
        result_step="middle",
        dependencies=["MiddleRule"],
        inputs={"as_of": date_input},
    )
    augmented = _with_rules(
        tbox,
        {"LeafRule": leaf, "MiddleRule": middle, "TopRule": top},
    )
    runner = ScriptedQueryRunner([_response(_rule_row("c-1", "leaf"))])

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "TopRule",
        {"as_of": "2026-08-25"},
        subjects=[{"customer_id": "c-1"}],
    )

    assert result["decisions"][0]["state"] == "matched"
    assert runner.calls[0][0]["where"] == {
        "snapshot_date": {"$lte": date(2026, 8, 25)},
        "customer_id": {"$in": ["c-1"]},
    }


def test_set_workflow_merges_evidence_in_input_order_and_deduplicates(tbox) -> None:
    children = {
        "FirstRule": _query_rule("First rule"),
        "SecondRule": _query_rule("Second rule"),
        "DuplicateRule": _query_rule("Duplicate rule"),
    }
    composite = _workflow_rule(
        "Evidence rule",
        [
            {"id": "first", "rule": "FirstRule"},
            {"id": "second", "rule": "SecondRule"},
            {"id": "duplicate", "rule": "DuplicateRule"},
            {
                "id": "combined",
                "combine": {
                    "operator": "any_of",
                    "inputs": ["first", "second", "duplicate"],
                },
            },
        ],
        result_step="combined",
        dependencies=list(children),
    )
    augmented = _with_rules(tbox, {**children, "EvidenceRule": composite})
    shared = {"fingerprint": "shared", "row_key": "c-1"}
    distinct = {"fingerprint": "distinct", "row_key": "c-1"}
    runner = ScriptedQueryRunner(
        [
            _response({"customer_id": "c-1", "balance_delta": "-1", "ref": shared}),
            _response({"customer_id": "c-1", "balance_delta": "-2", "ref": distinct}),
            _response({"customer_id": "c-1", "balance_delta": "-3", "ref": shared}),
        ]
    )

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "EvidenceRule", {}
    )

    assert result["matches"][0]["evidence"] == [
        {"step": "result", "ref": shared},
        {"step": "result", "ref": distinct},
    ]


def test_exclude_retains_evidence_from_first_input_only(tbox) -> None:
    composite = _workflow_rule(
        "Exclude evidence rule",
        [
            _query_step("included"),
            _query_step("excluded"),
            {
                "id": "remaining",
                "combine": {
                    "operator": "exclude",
                    "inputs": ["included", "excluded"],
                },
            },
        ],
        result_step="remaining",
    )
    augmented = _with_rules(tbox, {"ExcludeEvidenceRule": composite})
    runner = ScriptedQueryRunner(
        [
            _response(_rule_row("c-1", "included")),
            _response(_rule_row("c-2", "excluded")),
        ]
    )

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "ExcludeEvidenceRule", {}
    )

    assert result["matches"][0]["evidence"] == [
        {
            "step": "included",
            "ref": {"fingerprint": "included", "row_key": "c-1"},
        }
    ]


def test_assessed_step_distinguishes_not_matched_from_indeterminate(tbox) -> None:
    assessed = _workflow_rule(
        "Assessed rule",
        [_query_step("matches"), _query_step("assessed")],
        result_step="matches",
        assessed_step="assessed",
    )
    augmented = _with_rules(tbox, {"AssessedRule": assessed})
    runner = ScriptedQueryRunner(
        [
            _response(_rule_row("c-1", "matched")),
            _response(
                _rule_row("c-1", "assessed-1"),
                _rule_row("c-2", "assessed-2"),
            ),
        ]
    )

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "AssessedRule",
        {},
        subjects=[
            {"customer_id": "c-1"},
            {"customer_id": "c-2"},
            {"customer_id": "c-3"},
        ],
    )

    assert [decision["state"] for decision in result["decisions"]] == [
        "matched",
        "not_matched",
        "indeterminate",
    ]
    assert result["decisions"][1]["values"] == {}
    assert result["decisions"][1]["evidence"] == []
    assert result["decisions"][2]["evidence"] == []


def test_dependency_depth_budget_fails_closed(tbox) -> None:
    leaf = _query_rule("Depth leaf")
    middle = _workflow_rule(
        "Depth middle",
        [{"id": "leaf", "rule": "DepthLeaf"}],
        result_step="leaf",
        dependencies=["DepthLeaf"],
    )
    top = _workflow_rule(
        "Depth top",
        [{"id": "middle", "rule": "DepthMiddle"}],
        result_step="middle",
        dependencies=["DepthMiddle"],
    )
    augmented = _with_rules(
        tbox,
        {"DepthLeaf": leaf, "DepthMiddle": middle, "DepthTop": top},
    )

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            augmented,
            tbox_hash(augmented),
            ScriptedQueryRunner([]),
            max_dependency_depth=1,
        ).evaluate("DepthTop", {})

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "DepthTop"
    assert exc.value.details["rule_step"] == "evaluation"


def test_rule_dependency_requires_compatible_subject(tbox) -> None:
    date_input = {"type": "date", "description": "Assessment date."}
    incompatible = _workflow_rule(
        "Incompatible parent",
        [
            {
                "id": "account",
                "rule": "CustomerAccountBalanceDecline",
                "inputs": {"as_of": {"$input": "as_of"}},
            }
        ],
        result_step="account",
        dependencies=["CustomerAccountBalanceDecline"],
        inputs={"as_of": date_input},
    )
    augmented = _with_rules(tbox, {"IncompatibleParent": incompatible})

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(augmented, tbox_hash(augmented), ScriptedQueryRunner([])).evaluate(
            "IncompatibleParent", {"as_of": "2026-08-25"}
        )

    assert exc.value.code == "validation_error"
    assert "incompatible subject" in exc.value.message


def test_truncated_intermediate_step_fails_closed(tbox) -> None:
    composite = _workflow_rule(
        "Truncated composite",
        [
            _query_step("first"),
            _query_step("second"),
            {
                "id": "combined",
                "combine": {"operator": "all_of", "inputs": ["first", "second"]},
            },
        ],
        result_step="combined",
    )
    augmented = _with_rules(tbox, {"CompositeRule": composite})
    runner = ScriptedQueryRunner(
        [_response(_rule_row("c-1", "first"), truncated=True)]
    )

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
            "CompositeRule", inputs={}
        )

    assert exc.value.code == "rule_evaluation_incomplete"


def test_row_limit_pages_are_exhausted_before_set_composition(tbox) -> None:
    composite = _workflow_rule(
        "Paged composite",
        [
            _query_step("first"),
            _query_step("second"),
            {
                "id": "combined",
                "combine": {"operator": "all_of", "inputs": ["first", "second"]},
            },
        ],
        result_step="combined",
    )
    augmented = _with_rules(tbox, {"PagedComposite": composite})
    runner = ScriptedQueryRunner(
        [
            _response(
                _rule_row("c-1", "first-1"),
                truncated=True,
                next_cursor="first-page-2",
            ),
            _response(_rule_row("c-2", "first-2")),
            _response(_rule_row("c-2", "second-2")),
        ]
    )

    result = RuleEvaluator(augmented, tbox_hash(augmented), runner).evaluate(
        "PagedComposite", {}
    )

    assert [cursor for _, cursor in runner.calls] == [None, "first-page-2", None]
    assert [match["subject"] for match in result["matches"]] == [
        {"customer_id": "c-2"}
    ]


def test_intermediate_row_budget_fails_closed_before_another_page(tbox) -> None:
    composite = _workflow_rule(
        "Budget composite",
        [
            _query_step("first"),
            _query_step("second"),
            {
                "id": "combined",
                "combine": {"operator": "any_of", "inputs": ["first", "second"]},
            },
        ],
        result_step="combined",
    )
    augmented = _with_rules(tbox, {"BudgetComposite": composite})
    runner = ScriptedQueryRunner(
        [
            _response(
                _rule_row("c-1", "first-1"),
                truncated=True,
                next_cursor="first-page-2",
            )
        ]
    )

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            augmented,
            tbox_hash(augmented),
            runner,
            max_intermediate_rows=1,
        ).evaluate("BudgetComposite", {})

    assert exc.value.code == "rule_evaluation_incomplete"
    assert [cursor for _, cursor in runner.calls] == [None]
    assert exc.value.details["rule"] == "BudgetComposite"
    assert exc.value.details["rule_step"] == "first"


def test_subject_count_budget_fails_with_rule_and_step_details(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            tbox,
            tbox_hash(tbox),
            RowQueryRunner([]),
            max_subjects_per_call=1,
        ).evaluate(
            "CustomerBalanceDecline",
            {"as_of": "2026-08-25"},
            subjects=[{"customer_id": "c-1"}, {"customer_id": "c-2"}],
        )

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "CustomerBalanceDecline"
    assert exc.value.details["rule_step"] == "evaluation"


def test_page_size_budget_fails_with_rule_and_step_details(tbox) -> None:
    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            tbox,
            tbox_hash(tbox),
            RowQueryRunner([]),
            max_matches_per_page=1,
        ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"}, limit=2)

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "CustomerBalanceDecline"
    assert exc.value.details["rule_step"] == "evaluation"


def test_step_count_budget_fails_with_rule_and_step_details(tbox) -> None:
    composite = _workflow_rule(
        "Step budget",
        [_query_step("first"), _query_step("second"), {"id": "combined", "combine": {"operator": "any_of", "inputs": ["first", "second"]}}],
        result_step="combined",
    )
    augmented = _with_rules(tbox, {"StepBudget": composite})
    runner = ScriptedQueryRunner([_response(), _response()])

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            augmented, tbox_hash(augmented), runner, max_steps=1
        ).evaluate("StepBudget", {})

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "StepBudget"
    assert exc.value.details["rule_step"] == "second"


def test_wall_clock_budget_fails_with_rule_and_step_details(tbox) -> None:
    class SlowRunner(RowQueryRunner):
        def __call__(self, query, cursor=None, *, include_refs):
            time.sleep(0.01)
            return super().__call__(query, cursor, include_refs=include_refs)

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            tbox,
            tbox_hash(tbox),
            SlowRunner([]),
            timeout_seconds=0.001,
        ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"})

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "CustomerBalanceDecline"
    assert exc.value.details["rule_step"] == "result"


def test_rule_evaluation_emits_lifecycle_traces(tbox) -> None:
    traces: list[tuple[str, dict[str, Any]]] = []

    RuleEvaluator(
        tbox,
        tbox_hash(tbox),
        RowQueryRunner([_row("c-1")]),
        emit=lambda kind, **payload: traces.append((kind, payload)),
    ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"})

    assert [kind for kind, _ in traces] == [
        "rule_evaluation_started",
        "rule_plan_compiled",
        "rule_step_started",
        "rule_step_finished",
        "rule_evaluation_finished",
    ]
    assert {payload["rule"] for _, payload in traces} == {"CustomerBalanceDecline"}


def test_unexpected_runner_failure_reports_error_without_matches(tbox) -> None:
    from oda.runtime.metrics import get_metrics, reset_metrics

    traces: list[tuple[str, dict[str, Any]]] = []

    def failing_runner(*args, **kwargs):
        raise RuntimeError("runner failed")

    reset_metrics()
    with pytest.raises(RuntimeError, match="runner failed"):
        RuleEvaluator(
            tbox,
            tbox_hash(tbox),
            failing_runner,
            emit=lambda kind, **payload: traces.append((kind, payload)),
        ).evaluate("CustomerBalanceDecline", {"as_of": "2026-08-25"})

    rendered = get_metrics().render()
    assert 'oda_rule_evaluations_total{status="error"} 1' in rendered
    assert 'oda_rule_evaluations_total{status="success"}' not in rendered
    assert "oda_rule_matches_total" not in rendered
    kind, payload = traces[-1]
    assert kind == "rule_evaluation_finished"
    assert payload["rule"] == "CustomerBalanceDecline"
    assert payload["rule_step"] == "result"
    assert payload["status"] == "error"
    assert payload["matches"] == 0
    assert payload["duration_seconds"] >= 0


def test_native_optimizer_incomplete_result_fails_closed(tbox) -> None:
    class IncompleteOptimizer:
        def supports(self, plan, *, include_evidence):
            return True

        def execute(self, plan, budget):
            return RuleStepResult(records={}, assessed=set(), complete=False)

    with pytest.raises(OdaError) as exc:
        RuleEvaluator(
            tbox,
            tbox_hash(tbox),
            lambda *args, **kwargs: pytest.fail("native path should not query fallback"),
            optimizer=IncompleteOptimizer(),
        ).evaluate(
            "CustomerBalanceDecline",
            {"as_of": "2026-08-25"},
            include_evidence=False,
        )

    assert exc.value.code == "rule_evaluation_incomplete"
    assert exc.value.details["rule"] == "CustomerBalanceDecline"
    assert exc.value.details["rule_step"] == "result"
    assert exc.value.details["reason"] == "optimizer_incomplete"
