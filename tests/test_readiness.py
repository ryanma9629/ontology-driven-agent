"""Readiness includes side-effect-free executable Rule capability checks."""

from __future__ import annotations

from copy import deepcopy

from oda.application.readiness import readiness
from oda.context.recall import tbox_hash
from oda.rules.evaluator import RuleEvaluator
from oda.tbox.loader import load_tbox


class _Result:
    def scalar_one(self):
        return True


class _Connection:
    def execute(self, statement):
        return _Result()

    def close(self):
        pass


class _Engine:
    def connect(self):
        return _Connection()


def test_readiness_summarizes_rule_capabilities_without_executing_queries(monkeypatch) -> None:
    tbox = load_tbox("tests/fixtures/tbox_rules.yaml")
    tbox = deepcopy(tbox)
    tbox.rules = {
        name: tbox.rules[name]
        for name in (
            "CustomerNeedsReview",
            "CustomerBalanceDecline",
            "DecimalBalanceDecline",
            "DottedCustomerBalanceDecline",
        )
    }
    evaluator = RuleEvaluator(tbox, tbox_hash(tbox), lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("readiness queried a Rule")))
    original_compile = evaluator._compiler.compile

    def compile_with_one_unsupported(rule, inputs, **kwargs):
        if rule == "DottedCustomerBalanceDecline":
            raise RuntimeError("backend cannot compile this declaration")
        return original_compile(rule, inputs, **kwargs)

    monkeypatch.setattr(evaluator._compiler, "compile", compile_with_one_unsupported)

    result = readiness(tbox, _Engine(), evaluator)

    assert result["rules"] == {
        "total": 4,
        "semantic_only": 1,
        "declared_executable": 3,
        "backend_available": 2,
        "backend_unavailable": 1,
        "status": "degraded",
    }
    assert result["ok"] is False


def test_readiness_degrades_when_active_optimizer_declines_a_declared_rule() -> None:
    class UnsupportedOptimizer:
        def supports(self, plan, *, include_evidence):
            return False

    tbox = load_tbox("tests/fixtures/tbox_rules.yaml")
    tbox = deepcopy(tbox)
    tbox.rules = {
        name: tbox.rules[name]
        for name in ("CustomerNeedsReview", "CustomerBalanceDecline")
    }
    evaluator = RuleEvaluator(
        tbox,
        tbox_hash(tbox),
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("readiness queried a Rule")),
        optimizer=UnsupportedOptimizer(),
    )

    result = readiness(tbox, _Engine(), evaluator)

    assert result["rules"] == {
        "total": 2,
        "semantic_only": 1,
        "declared_executable": 1,
        "backend_available": 0,
        "backend_unavailable": 1,
        "status": "degraded",
    }
    assert result["ok"] is False
