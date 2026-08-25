"""Tests for deterministic T-Box ontology quality linting."""

from __future__ import annotations

import json

from oda.tbox.lint import lint_tbox
from oda.tbox.loader import parse_tbox
from oda.tbox.model import TBox
from oda.transport.cli.main import main


LINT_TARGET = {
    "version": 2,
    "object_types": {
        "Customer": {
            "description": "A customer.",
            "source": "customer",
            "properties": {
                "customer_id": {"type": "int", "description": "Stable identity."},
                "name": {"type": "string", "description": "Display name."},
                "created_at": {"type": "datetime", "description": "Source-system timestamp."},
            },
            "key": {"parts": ["customer_id"]},
            "title": "name",
        },
        "Order": {
            "description": "An order.",
            "source": "orders",
            "properties": {
                "order_id": {"type": "int", "description": "Stable identity."},
                "number": {"type": "string", "description": "Display number."},
            },
            "key": {"parts": ["order_id"]},
            "title": "number",
            "links": {
                "customer_id": {
                    "target": "Customer",
                    "cardinality": "N:1",
                    "source": {"via": "customer_id"},
                    "description": "Customer that placed the order.",
                }
            },
        },
    },
}


def test_lint_reports_non_blocking_ontology_quality_findings() -> None:
    tbox = parse_tbox(LINT_TARGET)

    findings = lint_tbox(tbox)
    by_code = {finding.code for finding in findings}

    assert "object.missing_aliases" in by_code
    assert "description.too_short" in by_code
    assert "property.technical_name" in by_code
    assert "link.technical_name" in by_code
    assert "link.missing_inverse" in by_code
    assert {finding.severity for finding in findings} == {"warning"}


def test_tbox_lint_cli_returns_zero_by_default(tmp_path, capsys) -> None:
    path = tmp_path / "tbox.yaml"
    path.write_text(
        """
version: 2
object_types:
  Customer:
    description: "A customer."
    source: customer
    properties:
      customer_id: { type: int, description: "Stable identity." }
      name: { type: string, description: "Display name." }
    key: { parts: [customer_id] }
    title: name
""",
        encoding="utf-8",
    )

    code = main(["tbox-lint", str(path)])

    assert code == 0
    output = capsys.readouterr().out
    assert "lint finding" in output
    assert "object.missing_aliases" in output


def test_tbox_lint_cli_can_emit_json(tmp_path, capsys) -> None:
    path = tmp_path / "tbox.yaml"
    path.write_text(
        """
version: 2
object_types:
  Customer:
    description: "A customer."
    source: customer
    properties:
      customer_id: { type: int, description: "Stable identity." }
      name: { type: string, description: "Display name." }
    key: { parts: [customer_id] }
    title: name
""",
        encoding="utf-8",
    )

    code = main(["tbox-lint", str(path), "--json"])

    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["summary"]["warnings"] >= 1
    assert any(item["code"] == "object.missing_aliases" for item in payload["findings"])


def test_tbox_lint_cli_can_fail_on_warning(tmp_path) -> None:
    path = tmp_path / "tbox.yaml"
    path.write_text(
        """
version: 2
object_types:
  Customer:
    description: "A customer."
    source: customer
    properties:
      customer_id: { type: int, description: "Stable identity." }
      name: { type: string, description: "Display name." }
    key: { parts: [customer_id] }
    title: name
""",
        encoding="utf-8",
    )

    assert main(["tbox-lint", str(path), "--fail-on", "warning"]) == 1


def test_lint_reports_deterministic_rule_authoring_findings() -> None:
    raw = {
        "version": 3,
        "object_types": {
            "Customer": {
                "description": "Customer information used for deterministic rule checks.",
                "source": "customers",
                "properties": {"customer_id": {"type": "int", "description": "Stable identity."}},
                "key": {"parts": ["customer_id"]},
                "title": "customer_id",
            },
            "Order": {
                "description": "Order information used for deterministic rule checks.",
                "source": "orders",
                "properties": {"order_id": {"type": "int", "description": "Stable identity."}},
                "key": {"parts": ["order_id"]},
                "title": "order_id",
            },
        },
        "rules": {
            "UnusedRule": {
                "description": "A rule with declarations that its implementation does not use.",
                "display_name": "Unused rule",
                "subject": "Customer",
                "statement": "A customer is included by deterministic rule processing.",
                "uses": {"object_types": ["Customer"], "rules": ["IsolatedRule"]},
                "outcome": {"name": "included", "description": "Customer is included."},
                "implementation": {
                    "query": {"select": "Order"},
                    "result": {"subject_key": {"customer_id": "customer_id"}, "scope_bindings": {}},
                },
            },
            "IsolatedRule": {
                "description": "A disconnected rule that lacks aliases and dependencies.",
                "display_name": "Isolated rule",
                "subject": "Customer",
                "statement": "A customer is included only when manually assessed.",
                "outcome": {"name": "isolated", "description": "Customer is isolated."},
            },
            "IndependentRule": {
                "description": "A standalone rule without declared dependencies or aliases.",
                "display_name": "Independent rule",
                "subject": "Customer",
                "statement": "A customer is considered independently without related evidence.",
                "outcome": {"name": "independent", "description": "Customer is independent."},
            },
        },
    }

    # Lint can inspect programmatically constructed drafts; parse_tbox correctly
    # rejects this undeclared implementation dependency as a hard Task 5 error.
    findings = lint_tbox(TBox.model_validate(raw))

    assert {finding.code for finding in findings} >= {
        "rule_missing_aliases",
        "rule_declared_object_unused",
        "rule_declared_dependency_unused",
        "rule_implementation_dependency_undeclared",
        "rule_isolated",
    }
