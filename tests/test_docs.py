"""User-facing documentation contracts for first-class T-Box Rules."""

from __future__ import annotations

import json
from pathlib import Path

from oda.tbox.loader import load_tbox


def test_chinook_v3_rule_smoke_fixture_is_executable_and_uses_an_immutable_threshold() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml")

    rule = tbox.rules["HighValueInvoice"]
    assert tbox.version == 3
    assert rule.subject == "Invoice"
    assert rule.constants["minimum_total"].type == "decimal"
    assert rule.implementation is not None
    assert rule.implementation.query is not None
    assert rule.implementation.query["select"] == "Invoice"
    assert rule.implementation.query["where"]["total"] == {
        "$gte": {"$constant": "minimum_total"}
    }


def test_rule_docs_define_the_supported_authoring_and_operations_boundary() -> None:
    authoring = Path("docs/AUTHORING_TBOX.md").read_text(encoding="utf-8")
    configuration = Path("docs/CONFIGURATION.md").read_text(encoding="utf-8")
    operations = Path("docs/OPERATIONS.md").read_text(encoding="utf-8")
    metrics = Path("docs/operations/metrics.md").read_text(encoding="utf-8")
    slo = Path("docs/operations/slo.md").read_text(encoding="utf-8")
    readme = Path("README.md").read_text(encoding="utf-8")
    capabilities = Path("CAPABILITIES.md").read_text(encoding="utf-8")

    for text in (authoring,):
        for required in (
            "semantic-only",
            "statement",
            "outcome",
            "constants",
            "inputs",
            "exact one-key",
            "single Query",
            "workflow",
            "subject_key",
            "scope_bindings",
            "assessed_step",
            "not_matched",
            "acyclic",
            "--strict",
            "tbox-lint",
        ):
            assert required in text
        assert text.count("version: 3") >= 3

    for name in (
        "max_steps",
        "max_dependency_depth",
        "max_subjects_per_call",
        "max_intermediate_rows",
        "max_matches_per_page",
        "timeout_seconds",
        "ODA_RULES_MAX_STEPS",
        "ODA_RULES_MAX_DEPENDENCY_DEPTH",
        "ODA_RULES_MAX_SUBJECTS_PER_CALL",
        "ODA_RULES_MAX_INTERMEDIATE_ROWS",
        "ODA_RULES_MAX_MATCHES_PER_PAGE",
        "ODA_RULES_TIMEOUT_SECONDS",
    ):
        assert name in configuration

    for required in (
        "evaluate_rule",
        "degraded",
        "rule_evaluation_incomplete",
        "pagination",
        "traces",
    ):
        assert required in operations
    for required in (
        "oda_rule_evaluations_total",
        "oda_rule_evaluation_duration_seconds",
        "oda_rule_evaluation_steps_total",
        "oda_rule_matches_total",
        "oda_rule_evaluation_incomplete_total",
    ):
        assert required in metrics
    assert "step_type" in metrics
    assert "rule_evaluation_incomplete" in slo

    for text in (readme, capabilities):
        assert "deterministic Rules" in text
        assert "Query DSL" in text
        assert "bounded orchestration" in text
        assert "Oda is a general-purpose rule engine." not in text


def test_generated_rule_tool_contract_is_checked_in() -> None:
    tools = Path("docs/TOOLS.md").read_text(encoding="utf-8")
    contract = json.loads(Path("docs/generated/tool-contracts.json").read_text(encoding="utf-8"))

    assert "## `evaluate_rule`" in tools
    assert any(tool["name"] == "evaluate_rule" for tool in contract["tools"])
