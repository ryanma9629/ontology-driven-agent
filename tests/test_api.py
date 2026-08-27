"""Tests for the REST transport: the five tools over FastAPI (SPEC §7/§8)."""

from __future__ import annotations

from contextlib import contextmanager
import os

import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient

from oda.transport.rest.app import create_app
from oda.application.service import OdaService
from oda.errors import OdaError
from oda.tbox.loader import load_tbox

TEST_DSN_URL = os.environ.get(
    "ODA_TEST_DSN", "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook"
)


API_KEY = "test-key"


def _post(client, url, payload):
    return client.post(url, json=payload, headers={"Authorization": f"Bearer {API_KEY}"})


def _make_client(engine, service=None, **kwargs):
    from oda.runtime.tenants import TenantRegistry

    registry = TenantRegistry()
    registry.register_service(
        API_KEY,
        service or OdaService(load_tbox("examples/chinook/tbox.yaml"), engine, **kwargs),
    )
    return TestClient(create_app(registry))


@pytest.fixture(scope="module")
def client(engine):
    return _make_client(engine)


def test_health(client) -> None:
    assert client.get("/health").json() == {"ok": True}


def test_ready_checks_tbox_database_and_pgvector(client) -> None:
    response = client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "checks": {
            "tenants": [{"tbox": "ok", "database": "ok", "pgvector": "ok"}]
        },
        "rules": {
            "total": 1,
            "semantic_only": 0,
            "declared_executable": 1,
            "backend_available": 1,
            "backend_unavailable": 0,
            "status": "ok",
        },
    }


def test_recall_ok_envelope(client) -> None:
    body = _post(client, "/tools/find_ontology_entities", {"query": "bill"}).json()
    assert body["ok"] is True
    assert body["data"]["cards"][0]["name"] == "Invoice"


def test_expand_ok_envelope(client) -> None:
    body = _post(client, "/tools/get_ontology_entity", {"concept": "Track"}).json()
    assert body["ok"] is True
    assert body["data"]["concept"]["name"] == "Track"


def test_domains_ok_envelope(client) -> None:
    body = _post(client, "/tools/list_ontology_entities", {"include_domains": True}).json()
    assert body["ok"] is True
    assert len(body["data"]["domains"]) == 3


def test_query_ok_envelope(client) -> None:
    body = _post(client, "/tools/query_abox", {"query": {"select": "Employee"}}).json()
    assert body["ok"] is True
    assert len(body["data"]["items"]) == 8


def test_evaluate_rule_uses_the_standard_success_envelope_and_admission() -> None:
    calls: dict[str, object] = {}

    class Service:
        @contextmanager
        def admit_tool(self, tool):
            calls["admitted"] = tool
            yield

        def evaluate_rule(self, **kwargs):
            calls["arguments"] = kwargs
            return {"rule": "EligibleCustomer", "matches": []}

    client = _make_client(None, service=Service())
    body = _post(
        client,
        "/tools/evaluate_rule",
        {
            "rule": "EligibleCustomer",
            "inputs": {"as_of": "2026-08-25"},
            "subjects": [{"customer_id": "c-1"}],
            "limit": 2,
            "cursor": "cursor-1",
            "include_evidence": False,
            "explain": True,
        },
    ).json()

    assert body == {"ok": True, "data": {"rule": "EligibleCustomer", "matches": []}}
    assert calls == {
        "admitted": "evaluate_rule",
        "arguments": {
            "rule": "EligibleCustomer",
            "inputs": {"as_of": "2026-08-25"},
            "subjects": [{"customer_id": "c-1"}],
            "limit": 2,
            "cursor": "cursor-1",
            "include_evidence": False,
            "explain": True,
        },
    }


@pytest.mark.parametrize(
    "code",
    [
        "unknown_rule",
        "rule_not_executable",
        "rule_input_missing",
        "rule_input_invalid",
        "rule_dependency_cycle",
        "rule_backend_unsupported",
        "rule_scope_invalid",
        "rule_evaluation_incomplete",
    ],
)
def test_evaluate_rule_errors_use_the_standard_envelope(code) -> None:
    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def evaluate_rule(self, **_kwargs):
            raise OdaError(code, f"{code} message", details={"reason": "budget"})

    body = _post(
        _make_client(None, service=Service()),
        "/tools/evaluate_rule",
        {"rule": "EligibleCustomer"},
    ).json()

    assert body["ok"] is False
    assert body["error"]["code"] == code
    assert body["error"]["details"] == {"reason": "budget"}
    assert body["error"]["hint"]


def test_query_error_envelope(client) -> None:
    body = _post(client, "/tools/query_abox", {"query": {"select": "Nope"}}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "unknown_concept"


def test_invoke_write_blocked_envelope(client) -> None:
    body = _post(
        client, "/tools/invoke_action",
        {"concept": "Playlist", "action": "rename", "key": 1, "args": {"name": "x"}},
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "action_needs_approval"


def test_invalid_request_body_envelope(client) -> None:
    body = _post(client, "/tools/find_ontology_entities", {"query": 123}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "validation_error"
    assert "Retry find_ontology_entities" in body["error"]["hint"]
    assert "query" in body["error"]["hint"]


def test_unknown_top_level_tool_argument_is_a_validation_error(client) -> None:
    body = _post(
        client,
        "/tools/find_ontology_entities",
        {"query": "invoice", "invented_option": True},
    ).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "validation_error"
    assert "invented_option" in body["error"]["message"]


def test_schema_drift_mapped_from_missing_table(tmp_path, engine) -> None:
    yaml_file = tmp_path / "ghost.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  Ghost:\n"
        "    description: maps to a missing table\n"
        "    source: missing_table\n"
        "    properties:\n"
            "      a: { type: string, description: value }\n",
        encoding="utf-8",
    )
    client = _make_client(engine, service=OdaService(load_tbox(str(yaml_file)), engine))
    body = _post(client, "/tools/query_abox", {"query": {"select": "Ghost"}}).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "schema_drift"


def test_statement_timeout_maps_to_timeout_code(tmp_path, engine) -> None:
    # SPEC §9: statement timeout 5s. A cancelled statement surfaces as the
    # 'timeout' code, not a generic db_error.
    yaml_file = tmp_path / "sleepy.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  Sleepy:\n"
        "    description: a property that sleeps per row\n"
        "    source: chinook.track\n"
        "    key: track_id\n"
        "    properties:\n"
            "      slow:\n"
            "        type: int\n"
            "        description: Delayed test expression.\n"
            "        source: \"pg_sleep(1)\"\n",
        encoding="utf-8",
    )
    timeout_engine = sa.create_engine(
        TEST_DSN_URL,
        connect_args={"options": "-c statement_timeout=200"},
    )
    try:
        client = _make_client(
            timeout_engine, service=OdaService(load_tbox(str(yaml_file)), timeout_engine)
        )
        body = _post(
            client, "/tools/query_abox", {"query": {"select": "Sleepy", "limit": 1}}
        ).json()
        assert body["ok"] is False
        assert body["error"]["code"] == "timeout"
    finally:
        timeout_engine.dispose()
    # a runtime SQL error (division by zero) must not leak the SQL text
    yaml_file = tmp_path / "boom.yaml"
    yaml_file.write_text(
        "version: 1\n"
        "object_types:\n"
        "  Boom:\n"
        "    description: a property that explodes at runtime\n"
        "    source: chinook.track\n"
        "    key: track_id\n"
        "    properties:\n"
            "      oops:\n"
            "        type: decimal\n"
            "        description: Failing test expression.\n"
            "        source: \"1/0\"\n",
        encoding="utf-8",
    )
    client = _make_client(engine, service=OdaService(load_tbox(str(yaml_file)), engine))
    response = _post(client, "/tools/query_abox", {"query": {"select": "Boom"}})
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "db_error"
    assert "1/0" not in response.text


def test_relate_endpoint(client) -> None:
    body = _post(client, "/tools/find_entity_paths", {"concept_a": "Customer", "concept_b": "Genre"}).json()
    assert body["ok"] is True
    assert body["data"]["paths"][0]["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]


def test_inspect_abox_values_endpoint(client) -> None:
    body = _post(client, "/tools/inspect_abox", {"mode": "values", "concept": "Customer", "property": "country"}).json()
    assert body["ok"] is True
    assert body["data"]["values"][0]["value"] == "USA"


def test_inspect_abox_sample_endpoint(client) -> None:
    body = _post(client, "/tools/inspect_abox", {"mode": "sample", "concept": "Customer", "limit": 2}).json()
    assert body["ok"] is True
    assert len(body["data"]["items"]) == 2
