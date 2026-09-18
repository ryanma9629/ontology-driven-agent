"""Readiness checks only the T-Box and configured A-Box service boundary."""

from __future__ import annotations

from fastapi.testclient import TestClient

from oda.abox.actions.contracts import ActionActor
from oda.application.readiness import readiness
from oda.runtime.tenants import TenantRegistry
from oda.tbox.loader import load_tbox
from oda.transport.rest.app import create_app


class _Result:
    def scalar_one(self):
        return True


class _Connection:
    def execute(self, statement):
        return _Result()

    def close(self):
        pass


class _Engine:
    def connect(self):
        return _Connection()


def test_readiness_checks_tbox_database_and_pgvector() -> None:
    result = readiness(load_tbox("examples/chinook/tbox.yaml"), _Engine())
    assert result == {"ok": True, "checks": {"tbox": "ok", "database": "ok", "pgvector": "ok"}}


def test_rest_readiness_aggregates_tenant_results() -> None:
    class ReadyService:
        action_identity = ActionActor("test", "ready")

        def readiness(self):
            return {"ok": True, "checks": {"tbox": "ok", "database": "ok", "pgvector": "ok"}}

    class FailedService:
        action_identity = ActionActor("test", "failed")

        def readiness(self):
            return {"ok": False, "checks": {"tbox": "ok", "database": "failed", "pgvector": "failed"}}

    registry = TenantRegistry()
    registry.register_service("ready", ReadyService())  # type: ignore[arg-type]
    registry.register_service("failed", FailedService())  # type: ignore[arg-type]
    response = TestClient(create_app(registry)).get("/ready")
    assert response.status_code == 503
    assert response.json() == {
        "ok": False,
        "checks": {"tenants": [
            {"tbox": "ok", "database": "ok", "pgvector": "ok"},
            {"tbox": "ok", "database": "failed", "pgvector": "failed"},
        ]},
    }
