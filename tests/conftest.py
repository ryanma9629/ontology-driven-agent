"""Shared integration-test infrastructure: the test database connection."""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa

TEST_DSN = os.environ.get(
    "ODA_TEST_DSN",
    "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook",
)
_REQUIRE_TEST_DB = os.environ.get("ODA_REQUIRE_TEST_DB") == "1"


def _db_unavailable_reason(require_vector: bool = False) -> str | None:
    """Return a safe availability error, without making local tests fail."""
    try:
        engine = sa.create_engine(TEST_DSN, connect_args={"connect_timeout": 2})
        with engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))
            if require_vector:
                vector_installed = conn.execute(
                    sa.text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                ).scalar_one()
                if not vector_installed:
                    return "pgvector extension is not installed"
        engine.dispose()
        return None
    except Exception as exc:  # noqa: BLE001 - test infrastructure needs the cause
        return f"connection failed ({type(exc).__name__})"


def _db_available() -> bool:
    return _db_unavailable_reason() is None


def pytest_sessionstart(session: pytest.Session) -> None:
    """Make CI fail before collection when its required DB is unavailable.

    Local contributors can still run hermetic tests without PostgreSQL.  CI
    sets ``ODA_REQUIRE_TEST_DB=1`` so database integration coverage cannot be
    silently converted into skipped tests.
    """
    if not _REQUIRE_TEST_DB:
        return
    reason = _db_unavailable_reason(require_vector=True)
    if reason is not None:
        raise pytest.UsageError(f"required test database is unavailable: {reason}")


@pytest.fixture(scope="module")
def engine():
    """A module-scoped engine; tests skip when the database is unreachable."""
    if not _db_available():
        if _REQUIRE_TEST_DB:
            pytest.fail("required test database is unavailable")
        pytest.skip("test database not reachable")
    e = sa.create_engine(TEST_DSN)
    yield e
    e.dispose()


@pytest.fixture(scope="module")
def vector_engine(engine):
    """The engine with the pgvector extension ensured (skips if unavailable)."""
    try:
        with engine.begin() as conn:
            conn.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception:
        if _REQUIRE_TEST_DB:
            pytest.fail("required test database is unavailable: pgvector extension")
        pytest.skip("pgvector extension not available")
    return engine
