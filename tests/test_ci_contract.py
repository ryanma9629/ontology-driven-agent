"""Regression checks for the CI database-integration gate."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys


def test_ci_runs_the_suite_with_a_required_pgvector_database() -> None:
    workflow = Path(".github/workflows/ci.yml")

    assert workflow.exists(), "CI workflow is missing"
    text = workflow.read_text(encoding="utf-8")
    assert "pgvector/pgvector" in text
    assert 'ODA_REQUIRE_TEST_DB: "1"' in text
    assert "ODA_TEST_DSN: postgresql+psycopg://postgres:oda@127.0.0.1:5432/chinook" in text
    assert "PGHOST: 127.0.0.1" in text
    assert 'PGPORT: "5432"' in text
    assert "PGUSER: postgres" in text
    assert "uv run --locked oda docs check" in text
    assert "examples/chinook/action_demo.py" in text
    assert "uv run --locked pytest -q" in text


def test_ci_seeds_a_checksum_pinned_chinook_database_with_pgvector() -> None:
    seed_script = Path(".github/scripts/load_chinook.sh")

    assert seed_script.exists(), "CI database seed script is missing"
    text = seed_script.read_text(encoding="utf-8")
    assert "examples/chinook/bootstrap.sh" in text
    assert "--skip-docker" in text


def test_chinook_example_has_reproducible_bootstrap_script_and_docs() -> None:
    script = Path("examples/chinook/bootstrap.sh")
    guide = Path("examples/chinook/README.md")

    assert script.exists(), "Chinook bootstrap script is missing"
    assert guide.exists(), "Chinook setup guide is missing"
    assert Path("examples/chinook/mcp-client.example.json").exists()
    assert not Path("examples/chinook/oda-mcp.json").exists()

    script_text = script.read_text(encoding="utf-8")
    assert 'CHINOOK_VERSION="v1.4.5"' in script_text
    assert "CHINOOK_SHA256=" in script_text
    assert "sha256sum --check --status" in script_text
    assert "pgvector/pgvector:pg18" in script_text
    assert "docker run" in script_text
    assert "--skip-docker" in script_text
    assert "CREATE EXTENSION IF NOT EXISTS vector" in script_text
    assert "uv run oda validate examples/chinook/tbox.yaml" in script_text
    assert "uv run oda demo --tbox examples/chinook/tbox.yaml" in script_text

    action_demo = Path("examples/chinook/action_demo.py")
    assert action_demo.exists(), "Chinook Action lifecycle demo is missing"
    demo_text = action_demo.read_text(encoding="utf-8")
    assert "Customer.lookup_invoices" in demo_text
    assert "migrate_action_metadata" in demo_text
    assert "never changes a Chinook business table" in demo_text

    guide_text = guide.read_text(encoding="utf-8")
    assert "mcp-client.example.json" in guide_text
    assert "optional" in guide_text
    assert "external MCP client" in guide_text
    assert "bash examples/chinook/bootstrap.sh" in guide_text
    assert "uv run oda demo --tbox examples/chinook/tbox.yaml" in guide_text
    assert "uv run oda demo --cli" in guide_text
    assert "uv run oda eval-recall" in guide_text
    assert "examples/chinook/recall_golden.yaml" in guide_text
    assert "action_demo.py" in guide_text


def test_public_docs_are_product_facing_and_layered() -> None:
    expected_docs = [
        Path("README.md"),
        Path("docs/TOOLS.md"),
        Path("docs/CONFIGURATION.md"),
        Path("docs/OPERATIONS.md"),
        Path("docs/AUTHORING_TBOX.md"),
        Path("examples/chinook/README.md"),
    ]
    for path in expected_docs:
        assert path.exists(), f"{path} is missing"

    assert not Path("docs/CAPABILITIES.md").exists()
    assert not Path("docs/CAPABILITIES.zh-CN.md").exists()

    readme = Path("README.md").read_text(encoding="utf-8")
    for internal_marker in ("docs/SPEC.md", "docs/adr/", "CAPABILITIES.md", "SPEC §", "ADR-"):
        assert internal_marker not in readme
    for public_doc in (
        "docs/TOOLS.md",
        "docs/CONFIGURATION.md",
        "docs/OPERATIONS.md",
        "docs/AUTHORING_TBOX.md",
        "examples/chinook/README.md",
    ):
        assert public_doc in readme


def test_required_database_mode_rejects_an_unreachable_database() -> None:
    env = {
        **os.environ,
        "ODA_REQUIRE_TEST_DB": "1",
        "ODA_TEST_DSN": "postgresql+psycopg://postgres:oda@127.0.0.1:1/chinook",
    }

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_tbox.py"],
        capture_output=True,
        check=False,
        encoding="utf-8",
        env=env,
    )

    assert result.returncode != 0
    assert "required test database is unavailable" in result.stdout + result.stderr
