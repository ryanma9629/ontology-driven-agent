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
    assert "uv run --locked oda docs check" in text
    assert "uv run --locked pytest -q" in text


def test_ci_seeds_a_checksum_pinned_chinook_database_with_pgvector() -> None:
    seed_script = Path(".github/scripts/load_chinook.sh")

    assert seed_script.exists(), "CI database seed script is missing"
    text = seed_script.read_text(encoding="utf-8")
    assert 'CHINOOK_VERSION="v1.4.5"' in text
    assert "CHINOOK_SHA256=" in text
    assert "sha256sum --check --status" in text
    assert "CREATE EXTENSION IF NOT EXISTS vector" in text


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
