"""Side-effect-free dependency readiness checks for the application service."""

from __future__ import annotations

import time

import sqlalchemy as sa

from ..rules.evaluator import RuleEvaluator
from ..runtime.metrics import get_metrics
from ..tbox.model import TBox


def readiness(tbox: TBox, engine: sa.Engine, rule_evaluator: RuleEvaluator | None = None) -> dict:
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
    rules = _rule_readiness(tbox, rule_evaluator)
    return {
        "ok": all(value == "ok" for value in checks.values()) and rules["status"] == "ok",
        "checks": checks,
        "rules": rules,
    }


def _rule_readiness(tbox: TBox, evaluator: RuleEvaluator | None) -> dict:
    """Statically verify executable Rule declarations without querying data."""
    if evaluator is None:
        evaluator = RuleEvaluator(tbox, "readiness", _readiness_query_forbidden)
    return evaluator.readiness_summary()


def _readiness_query_forbidden(*args, **kwargs):
    raise RuntimeError("Rule readiness must not execute a query")
