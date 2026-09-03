"""User-facing documentation contracts for semantic T-Box Rules."""

from __future__ import annotations

import json
from pathlib import Path


def test_analysis_skill_matches_public_link_and_validation_contract():
    text = Path("skills/oda-abox-analysis/SKILL.md").read_text(encoding="utf-8")
    assert "source.link = target_alias" in text
    assert 'mode="validate"' in text
    assert "generated Link join fragment" not in text
    assert "schema_mapping_required" in text

from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.tbox.loader import load_tbox


def test_chinook_v4_rule_smoke_fixture_is_a_business_definition() -> None:
    tbox = load_tbox("examples/chinook/tbox.yaml", strict=True)
    rule = tbox.rules["high_value_invoice"]
    assert tbox.version == 4
    assert compile_semantic_catalog(tbox, "chinook").navigation("Customer", "invoices").is_inverse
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


def test_current_guidance_uses_modeled_sql_and_has_no_query_planner() -> None:
    current_guidance = [
        Path("README.md"),
        Path("CAPABILITIES.md"),
        Path("docs/SPEC.md"),
        Path("docs/AUTHORING_TBOX.md"),
        Path("skills/oda-abox-analysis/SKILL.md"),
        Path("skills/oda-conversation-context/SKILL.md"),
    ]
    content = "\n".join(path.read_text(encoding="utf-8") for path in current_guidance)

    assert "Modeled SQL" in content
    assert "plan_abox_query" not in content
    assert "Query DSL" not in content


def test_current_docs_match_the_agent_agnostic_query_contract() -> None:
    context = Path("CONTEXT.md").read_text(encoding="utf-8")
    spec = Path("docs/SPEC.md").read_text(encoding="utf-8")
    product_form = Path("docs/adr/0008-product-form.md").read_text(encoding="utf-8")
    chinook = Path("examples/chinook/README.md").read_text(encoding="utf-8")

    assert "external Agent" in context
    assert "sessions stay on the snapshot" not in context
    assert "Nine tools" in spec
    assert "mode=\"validate\"" in spec
    assert "expected_schema_ver" in spec
    assert "plan_abox_query" not in product_form
    assert "9 MCP tools" in chinook
    assert "matching normalized request" in chinook


def test_modeled_sql_authoring_and_metrics_docs_match_the_runtime_contract() -> None:
    """Current docs must not weaken v4 Links or invent observability labels."""
    adr = Path("docs/adr/0010-modeled-sql-and-canonical-links.md").read_text(encoding="utf-8")
    design = Path("docs/superpowers/specs/2026-08-29-modeled-sql-query-design.md").read_text(
        encoding="utf-8"
    )
    context = Path("CONTEXT.md").read_text(encoding="utf-8")
    metrics = Path("docs/operations/metrics.md").read_text(encoding="utf-8")

    for text in (adr, design, context):
        assert "explicit object-form inverse" in text
        assert "not optional" in text
        assert "deterministic" in text

    for label in (
        "api_key",
        "concept",
        "dsl",
        "object_id",
        "query",
        "request_id",
        "rule",
        "row_key",
        "sql",
        "tenant",
        "tenant_id",
        "value",
    ):
        assert label in metrics
    assert "step_type" not in metrics
    assert "Rule evaluation" not in metrics


def test_spec_distinguishes_canonical_links_from_derived_relations() -> None:
    spec = Path("docs/SPEC.md").read_text(encoding="utf-8")
    context = Path("CONTEXT.md").read_text(encoding="utf-8")
    adr = Path("docs/adr/0011-derived-relations-in-modeled-sql.md")

    assert "Derived Relation" in spec
    assert "Model-to-Model" in spec and "canonical Link" in spec
    assert "Derived Relation" in context
    assert adr.exists()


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
