"""User-facing documentation contracts for semantic T-Box Rules."""

from __future__ import annotations

import json
from pathlib import Path

from oda.tbox.loader import load_tbox


def test_chinook_v3_rule_smoke_fixture_is_a_business_definition() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml")
    rule = tbox.rules["high_value_invoice"]
    assert tbox.version == 3
    assert rule.name == "High-value invoice"
    assert "recorded total" in rule.definition
    assert rule.purpose
    assert rule.domains == ["sales"]


def test_rule_docs_define_the_semantic_authoring_boundary() -> None:
    authoring = Path("docs/AUTHORING_TBOX.md").read_text(encoding="utf-8")
    configuration = Path("docs/CONFIGURATION.md").read_text(encoding="utf-8")
    operations = Path("docs/OPERATIONS.md").read_text(encoding="utf-8")
    metrics = Path("docs/operations/metrics.md").read_text(encoding="utf-8")
    readme = Path("README.md").read_text(encoding="utf-8")
    capabilities = Path("CAPABILITIES.md").read_text(encoding="utf-8")

    for required in ("name", "purpose", "definition", "aliases", "domains", "snake_case"):
        assert required in authoring
    assert "not independently executable" in authoring
    assert "evaluate_rule" not in authoring
    assert "ODA_RULES_" not in configuration
    assert "evaluate_rule" not in operations
    assert "oda_rule_evaluation" not in metrics
    for text in (readme, capabilities):
        assert "semantic rules" in text.lower()
        assert "not a general-purpose rule engine" in text or "does not execute Rules" in text


def test_generated_contract_excludes_rule_evaluation() -> None:
    tools = Path("docs/TOOLS.md").read_text(encoding="utf-8")
    contract = json.loads(Path("docs/generated/tool-contracts.json").read_text(encoding="utf-8"))
    assert "## `evaluate_rule`" not in tools
    assert all(tool["name"] != "evaluate_rule" for tool in contract["tools"])


def test_external_agent_skills_are_documented_and_rules_remain_semantic() -> None:
    readme = Path("README.md").read_text(encoding="utf-8")
    configuration = Path("docs/CONFIGURATION.md").read_text(encoding="utf-8")
    tools = Path("docs/TOOLS.md").read_text(encoding="utf-8")

    for path in (
        Path("skills/oda-ontology-discovery/SKILL.md"),
        Path("skills/oda-abox-analysis/SKILL.md"),
        Path("skills/oda-conversation-context/SKILL.md"),
    ):
        assert path.exists()
    assert "## Agent skills" in readme
    assert "skills/oda-ontology-discovery" in readme
    assert "skills/oda-abox-analysis" in readme
    assert "skills/oda-conversation-context" in readme
    assert "client-side" in configuration
    assert "evaluation metadata" not in tools
