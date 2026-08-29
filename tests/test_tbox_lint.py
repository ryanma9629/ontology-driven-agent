"""Tests for deterministic T-Box ontology quality linting."""

from __future__ import annotations

from copy import deepcopy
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


def test_lint_accepts_semantic_rules_without_execution_analysis() -> None:
    raw = {
        "version": 3,
        "object_types": {
            "Customer": {
                "description": "Customer information.", "source": "customers",
                "properties": {"customer_id": {"type": "int", "description": "Stable identity."}},
                "key": {"parts": ["customer_id"]}, "title": "customer_id",
            },
        },
        "rules": {
            "customer_review": {
                "name": "Customer review",
                "definition": "A customer requires review under the approved policy.",
            },
        },
    }
    findings = lint_tbox(TBox.model_validate(raw))
    assert all(not finding.code.startswith("rule_") for finding in findings)


def test_lint_reports_v4_migration_findings_for_legacy_links_and_internal_properties() -> None:
    raw = deepcopy(LINT_TARGET)
    raw["object_types"]["Customer"]["properties"]["orphan_key"] = {
        "type": "int",
        "visibility": "internal",
        "description": "A source key that does not participate in a semantic binding.",
    }
    raw["object_types"]["Customer"]["links"] = {
        "orders": {
            "target": "Order",
            "cardinality": "1:N",
            "source": {"via": "customer_id"},
            "inverse": "customer_id",
            "description": "Orders placed by this customer.",
        }
    }
    raw["object_types"]["Order"]["links"]["customer_id"]["inverse"] = "orders"
    raw["object_types"]["Order"]["links"]["legacy_match"] = {
        "target": "Customer",
        "cardinality": "N:1",
        "source": {"condition": "orders.customer_id = customer.customer_id"},
        "description": "A legacy raw condition relationship.",
    }

    codes = {finding.code for finding in lint_tbox(TBox.model_validate(raw))}

    assert {
        "link.legacy_source",
        "link.raw_condition",
        "link.duplicate_inverse",
        "property.unused_internal",
    } <= codes
