"""Unit tests for per-tenant transport admission controls."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from oda.abox.actions.contracts import ActionActor
from oda.application.admission import AdmissionController
from oda.transport.rest.app import create_app
from oda.transport.mcp import create_mcp
from oda.runtime.config import RateLimitConfig
from oda.errors import OdaError
from oda.runtime.tenants import TenantRegistry


class _TransportService:
    def __init__(self) -> None:
        self._admission = AdmissionController(RateLimitConfig(requests_per_minute=60, burst=1))
        self.action_identity = ActionActor("test", "service")

    def admit_tool(self, tool: str):
        return self._admission.admit(tool)

    def domains(self) -> dict:
        return {"domains": []}

    def list_ontology_entities(self, domain=None, kind=None) -> dict:
        return {"concepts": []}

    def expand(self, concept: str, kind=None) -> dict:
        return {"concept": {"name": concept}}

    def readiness(self) -> dict:
        return {"ok": True, "checks": {"tbox": "ok", "database": "ok", "pgvector": "ok"}}


def test_request_rate_limit_reports_retry_and_metric() -> None:
    now = [100.0]
    controller = AdmissionController(
        RateLimitConfig(requests_per_minute=60, burst=2), time_fn=lambda: now[0]
    )

    with controller.admit("get_ontology_entity"):
        pass
    with controller.admit("get_ontology_entity"):
        pass
    with pytest.raises(OdaError) as exc:
        controller.admit("get_ontology_entity")

    assert exc.value.code == "rate_limited"
    assert exc.value.details == {"reason": "requests_per_minute", "retry_after_seconds": 1}

    now[0] += 1.0
    with controller.admit("get_ontology_entity"):
        pass


def test_query_concurrency_is_released_after_tool_finishes() -> None:
    controller = AdmissionController(
        RateLimitConfig(
            requests_per_minute=1000,
            burst=1000,
            max_concurrent_requests=2,
            max_concurrent_queries=1,
        )
    )

    first = controller.admit("query_abox")
    first.__enter__()
    try:
        with pytest.raises(OdaError) as exc:
            controller.admit("query_abox")
        assert exc.value.details["reason"] == "concurrent_queries"
        assert exc.value.details["retry_after_seconds"] == 1
    finally:
        first.__exit__(None, None, None)

    with controller.admit("query_abox"):
        pass


def test_rest_tool_calls_share_the_per_tenant_rate_limit() -> None:
    registry = TenantRegistry()
    registry.register_service("key", _TransportService())
    client = TestClient(create_app(registry))
    headers = {"Authorization": "Bearer key"}

    assert client.post(
        "/tools/list_ontology_entities",
        json={"include_domains": True},
        headers=headers,
    ).json()["ok"] is True
    blocked = client.post(
        "/tools/list_ontology_entities",
        json={"include_domains": True},
        headers=headers,
    ).json()
    assert blocked["error"]["code"] == "rate_limited"
    assert blocked["error"]["details"]["retry_after_seconds"] == 1


def test_mcp_tool_calls_share_the_same_admission_contract() -> None:
    import asyncio
    import json

    mcp = create_mcp(_TransportService())
    first = asyncio.run(mcp.call_tool("get_ontology_entity", {"concept": "Invoice"}))
    second = asyncio.run(mcp.call_tool("get_ontology_entity", {"concept": "Invoice"}))

    def body(result):
        return result[1] if isinstance(result, tuple) else json.loads(result[0].text)

    assert body(first)["ok"] is True
    assert body(second)["error"]["code"] == "rate_limited"


def test_ready_returns_503_when_a_tenant_dependency_is_unavailable() -> None:
    class Unready(_TransportService):
        def readiness(self) -> dict:
            return {"ok": False, "checks": {"tbox": "ok", "database": "failed", "pgvector": "failed"}}

    registry = TenantRegistry()
    registry.register_service("key", Unready())
    response = TestClient(create_app(registry)).get("/ready")

    assert response.status_code == 503
    assert response.json()["checks"]["tenants"] == [
        {"tbox": "ok", "database": "failed", "pgvector": "failed"}
    ]
