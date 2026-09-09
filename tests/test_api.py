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
    }


def test_recall_ok_envelope(client) -> None:
    body = _post(client, "/tools/find_ontology_entities", {"query": "bill"}).json()
    assert body["ok"] is True
    assert body["data"]["cards"][0]["name"] == "Invoice"


def test_expand_ok_envelope(client) -> None:
    body = _post(client, "/tools/get_ontology_entity", {"concept": "Track"}).json()
    assert body["ok"] is True
    assert body["data"]["concept"]["name"] == "Track"
    assert body["data"]["concept"]["query_context"]["from"] == "FROM Track AS track"


def test_query_schema_preserves_legacy_decimal_serialization(client, engine):
    from fastapi import FastAPI
    from oda.transport.rest.envelope import guard

    sql = "SELECT i.total AS total FROM Invoice AS i ORDER BY i.invoice_id LIMIT 1"
    service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
    baseline = FastAPI()

    @baseline.post("/query")
    @guard
    def legacy_query() -> dict:
        return service.query(sql)

    result = _post(client, "/tools/query_abox", {
        "sql": sql,
    }).json()
    assert result["ok"] is True
    # The locked FastAPI version already serializes the old -> dict route
    # through Pydantic. Compare actual HTTP output, not jsonable_encoder alone.
    assert result == TestClient(baseline).post("/query").json()
    assert isinstance(result["data"]["items"][0]["total"], str)
    schema = client.get("/openapi.json").json()
    response = schema["paths"]["/tools/query_abox"]["post"]["responses"]["200"]
    assert response["content"]["application/json"]["schema"]["$ref"].endswith("/QueryToolResult")


def test_modeled_sql_recipe_endpoint(client) -> None:
    body = _post(
        client,
        "/tools/get_modeled_sql_recipe",
        {"recipe": "ranked_aggregate", "root_model": "Invoice"},
    ).json()
    assert body["ok"] is True
    assert body["data"]["recipe"] == "ranked_aggregate"
    assert body["data"]["query_context"]["from"] == "FROM Invoice AS invoice"
    assert body["data"]["evidence_requirements"][0]["required"] is True


def test_modeled_sql_recipe_endpoint_accepts_a_public_link_path(client) -> None:
    body = _post(
        client,
        "/tools/get_modeled_sql_recipe",
        {
            "recipe": "ranked_aggregate",
            "root_model": "Customer",
            "link_path": ["invoices", "lines", "track", "album", "artist"],
        },
    ).json()

    assert body["ok"] is True
    assert body["data"]["path_context"]["target_model"] == "Artist"
    assert "customer.invoices = invoice" in body["data"]["template"]
    assert "__oda_" not in str(body)


def test_modeled_sql_recipe_endpoint_returns_a_bounded_segment_plan(client) -> None:
    body = _post(
        client,
        "/tools/get_modeled_sql_recipe",
        {
            "recipe": "segmented_aggregate",
            "root_model": "Customer",
            "link_path": ["invoices", "lines", "track", "genre"],
        },
    ).json()

    assert body["ok"] is True
    assert body["data"]["stages"][0]["max_result_rows"] == 10
    assert body["data"]["stages"][1]["max_segments"] == 3


def test_domains_ok_envelope(client) -> None:
    body = _post(client, "/tools/list_ontology_entities", {"include_domains": True}).json()
    assert body["ok"] is True
    assert len(body["data"]["domains"]) == 3


def test_query_abox_accepts_modeled_sql(client) -> None:
    body = _post(
        client,
        "/tools/query_abox",
        {
            "sql": "SELECT e.employee_id AS employee_id FROM Employee AS e LIMIT 1",
            "parameters": {},
        },
    ).json()
    assert body["ok"] is True
    assert body["data"]["items"]


def test_rule_evaluation_route_is_not_exposed(client) -> None:
    assert _post(client, "/tools/evaluate_rule", {"rule": "eligible_customer"}).status_code == 404


def test_query_error_envelope(client) -> None:
    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1", "parameters": {}},
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "validation_error"


def test_invoke_write_blocked_envelope(client) -> None:
    body = _post(
        client, "/tools/invoke_action",
        {"mode": "execute", "concept": "Playlist", "action": "rename", "key": 1, "args": {"name": "x"}, "idempotency_key": "denied-api"},
    ).json()
    assert body["ok"] is False
    assert body["error"]["code"] == "permission_denied"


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
    body = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT g.a AS a FROM Ghost AS g LIMIT 1", "parameters": {}},
    ).json()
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
            client,
            "/tools/query_abox",
            {"sql": "SELECT s.slow AS slow FROM Sleepy AS s LIMIT 1", "parameters": {}},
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
    response = _post(
        client,
        "/tools/query_abox",
        {"sql": "SELECT b.oops AS oops FROM Boom AS b LIMIT 1", "parameters": {}},
    )
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "db_error"
    assert "1/0" not in response.text


def test_relate_endpoint(client) -> None:
    body = _post(client, "/tools/find_entity_paths", {"concept_a": "Customer", "concept_b": "Genre"}).json()
    assert body["ok"] is True
    assert body["data"]["paths"][0]["concepts"] == ["Customer", "Invoice", "InvoiceLine", "Track", "Genre"]
    assert body["data"]["paths"][0]["query_context"]["from_and_joins"].startswith("FROM Customer AS customer")


def test_inspect_abox_values_endpoint(client) -> None:
    body = _post(client, "/tools/inspect_abox", {"mode": "values", "concept": "Customer", "property": "country"}).json()
    assert body["ok"] is True
    assert body["data"]["values"][0]["value"] == "USA"


def test_inspect_abox_sample_endpoint(client) -> None:
    body = _post(client, "/tools/inspect_abox", {"mode": "sample", "concept": "Customer", "limit": 2}).json()
    assert body["ok"] is True
    assert len(body["data"]["items"]) == 2
