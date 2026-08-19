"""Shared integration-test infrastructure: the test database connection."""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa

TEST_DSN = os.environ.get(
    "ONTODA_TEST_DSN",
    "postgresql+psycopg://postgres:ontoda@127.0.0.1:55433/chinook",
)


def _db_available() -> bool:
    try:
        engine = sa.create_engine(TEST_DSN, connect_args={"connect_timeout": 2})
        with engine.connect() as conn:
            conn.execute(sa.text("SELECT 1"))
        engine.dispose()
        return True
    except Exception:
        return False


@pytest.fixture(scope="module")
def engine():
    """A module-scoped engine; tests skip when the database is unreachable."""
    if not _db_available():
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
        pytest.skip("pgvector extension not available")
    return engine
