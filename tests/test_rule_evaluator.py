"""Deterministic evaluation tests for executable single-Query Rules."""

from __future__ import annotations

import base64
import json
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
from oda.rules.evaluator import RuleEvaluator
from oda.tbox.loader import load_tbox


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

    def __call__(self, query: dict[str, Any], *, include_refs: bool) -> dict[str, Any]:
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

    def __call__(self, query: dict[str, Any], *, include_refs: bool) -> dict[str, Any]:
        parsed = Query.model_validate(query)
        validate_query_semantics(self.tbox, parsed)
        return super().__call__(query, include_refs=include_refs)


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
