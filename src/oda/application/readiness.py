"""Side-effect-free dependency readiness checks for the application service."""

from __future__ import annotations

import time

import sqlalchemy as sa

from ..runtime.metrics import get_metrics
from ..tbox.model import TBox


def readiness(tbox: TBox, engine: sa.Engine) -> dict:
    """Check T-Box, PostgreSQL, and pgvector availability without indexing."""
    checks = {"tbox": "failed", "database": "failed", "pgvector": "failed"}
    metrics = get_metrics()

    def record(check: str, operation) -> bool:
        started = time.perf_counter()
        try:
            operation()
        except Exception:
            ok = False
        else:
            ok = True
        metrics.inc("oda_readiness_checks_total", check=check, ok=str(ok).lower())
        metrics.observe("oda_readiness_check_latency_seconds", time.perf_counter() - started, check=check)
        checks[check] = "ok" if ok else "failed"
        return ok

    record("tbox", lambda: tbox)
    connection = None

    def checkout_and_ping() -> None:
        nonlocal connection
        connection = engine.connect()
        connection.execute(sa.text("SELECT 1"))

    try:
        database_ready = record("database", checkout_and_ping)
        if database_ready and connection is not None:
            def check_pgvector() -> None:
                vector_ready = connection.execute(
                    sa.text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                ).scalar_one()
                if not vector_ready:
                    raise RuntimeError("pgvector extension unavailable")

            record("pgvector", check_pgvector)
        else:
            metrics.inc("oda_readiness_checks_total", check="pgvector", ok="false")
            metrics.observe("oda_readiness_check_latency_seconds", 0.0, check="pgvector")
    finally:
        if connection is not None:
            connection.close()
    return {
        "ok": all(value == "ok" for value in checks.values()),
        "checks": checks,
    }
