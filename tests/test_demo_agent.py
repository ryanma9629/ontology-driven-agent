"""Tests for the reference demo agent (F1-B): a pull-based tool loop.

The chat endpoint is mocked (httpx MockTransport); no real LLM is used.
"""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal
import io
import json

import httpx
import pytest

from oda.agent import ChatClient, Conversation as StrictConversation, DemoAgent as StrictDemoAgent, TOOL_SPECS
from oda.application.service import OdaService
from oda.errors import OdaError
from oda.abox.modeled_sql.catalog import compile_semantic_catalog
from oda.tbox.loader import load_tbox


class DemoAgent(StrictDemoAgent):
    """Keep focused legacy tool-loop tests independent of final evidence selection."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._require_final_evidence = False


class Conversation(StrictConversation):
    """Keep focused dialogue tests independent of final evidence selection."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._require_final_evidence = False


def _chat_client(handler) -> ChatClient:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ChatClient(
        "https://example.com/v1", "sk-test", "qwen-test", client=client
    )


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


@pytest.fixture(scope="module")
def berka_catalog():
    return compile_semantic_catalog(load_tbox("examples/berka/tbox.yaml"), "test")


@pytest.fixture(scope="module")
def chinook_catalog():
    return compile_semantic_catalog(load_tbox("examples/chinook/tbox.yaml"), "test")


def _tool_call_response(tool_calls, call_id="call_1") -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": tc["name"],
                                "arguments": json.dumps(tc["arguments"]),
                            },
                        }
                        for tc in tool_calls
                    ],
                }
            }
        ]
    }


def _content_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text, "tool_calls": None}}]}


def _force_response_budget_truncation(service, monkeypatch, sql: str) -> None:
    """Make one execute response look like a service row-budget cap."""
    real_query = service.query
    preflight_sql: dict[str, str] = {}

    def truncated_query(query, parameters=None, **kwargs):
        result = real_query(query, parameters, **kwargs)
        if kwargs.get("mode") == "validate":
            preflight_sql[result["preflight_id"]] = query
        executed_sql = preflight_sql.get(kwargs.get("preflight_id"), query)
        if kwargs.get("mode", "execute") == "execute" and executed_sql == sql:
            return {
                **result,
                "items": result["items"][:20],
                "truncated": True,
                "metadata": {
                    **result["metadata"],
                    "effective_limit": 20,
                    "truncation_reasons": ["row_limit"],
                },
            }
        return result

    monkeypatch.setattr(service, "query", truncated_query)


def test_public_tool_specs_registered() -> None:
    names = {t["function"]["name"] for t in TOOL_SPECS}
    assert names == {
        "find_ontology_entities",
        "get_ontology_entity",
        "get_modeled_sql_recipe",
        "query_abox",
        "invoke_action",
        "find_entity_paths",
        "inspect_abox",
        "find_properties",
        "list_ontology_entities",
    }


@pytest.mark.parametrize(
    ("tool", "arguments", "expected_call"),
    [
        ("get_ontology_entity", {"concept": "EligibleCustomer", "kind": "rule"}, ("get_ontology_entity", "EligibleCustomer", "rule")),
        ("list_ontology_entities", {"domain": "sales", "kind": "rule"}, ("list_ontology_entities", "sales", "rule")),
    ],
)
def test_demo_runner_forwards_rule_kind_for_discovery_tools(tool, arguments, expected_call) -> None:
    from oda.agent.tool_runner import _run_tool

    class Service:
        def expand(self, concept, kind=None):
            assert expected_call == ("get_ontology_entity", concept, kind)
            return {"concept": {"name": concept, "kind": kind}}

        def list_ontology_entities(self, domain=None, kind=None):
            assert expected_call == ("list_ontology_entities", domain, kind)
            return {"concepts": []}

    result = _run_tool(Service(), tool, arguments)  # type: ignore[arg-type]
    assert result["ok"] is True


def test_demo_runner_forwards_collision_kinds_for_relate() -> None:
    from oda.agent.tool_runner import _run_tool

    class Service:
        def relate(self, concept_a, concept_b, kind_a=None, kind_b=None):
            assert (concept_a, concept_b, kind_a, kind_b) == (
                "EligibleCustomer", "Customer", "rule", "object_type"
            )
            return {"paths": []}

    result = _run_tool(
        Service(),  # type: ignore[arg-type]
        "find_entity_paths",
        {
            "concept_a": "EligibleCustomer",
            "concept_b": "Customer",
            "kind_a": "rule",
            "kind_b": "object_type",
        },
    )

    assert result == {"ok": True, "data": {"paths": []}}


def test_demo_runner_forwards_modeled_sql_recipe() -> None:
    from oda.agent.tool_runner import _run_tool

    class Service:
        def modeled_sql_recipe(self, recipe, root_model):
            assert (recipe, root_model) == ("exists", "Invoice")
            return {"recipe": recipe, "root_model": root_model}

    result = _run_tool(
        Service(),  # type: ignore[arg-type]
        "get_modeled_sql_recipe",
        {"recipe": "exists", "root_model": "Invoice"},
    )
    assert result == {"ok": True, "data": {"recipe": "exists", "root_model": "Invoice"}}


def test_demo_runner_forwards_modeled_sql_recipe_link_path() -> None:
    from oda.agent.tool_runner import _run_tool

    class Service:
        def modeled_sql_recipe(self, recipe, root_model, link_path):
            assert (recipe, root_model, link_path) == (
                "ranked_aggregate",
                "Customer",
                ["invoices", "lines"],
            )
            return {"recipe": recipe, "root_model": root_model, "link_path": link_path}

    result = _run_tool(
        Service(),  # type: ignore[arg-type]
        "get_modeled_sql_recipe",
        {
            "recipe": "ranked_aggregate",
            "root_model": "Customer",
            "link_path": ["invoices", "lines"],
        },
    )

    assert result["ok"] is True
    assert result["data"]["link_path"] == ["invoices", "lines"]


def test_segmented_aggregate_recipe_bounds_multi_model_analysis_in_one_agent_plan(service) -> None:
    """An Agent gets a bounded segment plan, then preflights and executes its aggregate stage."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    selected_segments: list[str] = []
    sql = """
        WITH segment_totals AS (
          SELECT genre.name AS segment_value,
                 SUM(invoice_line.unit_price) AS metric
          FROM Customer AS customer
          JOIN Invoice AS invoice ON customer.invoices = invoice
          JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line
          JOIN Track AS track ON invoice_line.track = track
          JOIN Genre AS genre ON track.genre = genre
          GROUP BY genre.name
        )
        SELECT segment_totals.segment_value AS segment_value,
               segment_totals.metric AS metric
        FROM segment_totals AS segment_totals
        ORDER BY segment_totals.metric DESC
        LIMIT 10
    """
    drill_down_sql = """
        SELECT track.name AS detail_value,
               SUM(invoice_line.unit_price) AS metric
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line
        JOIN Track AS track ON invoice_line.track = track
        JOIN Genre AS genre ON track.genre = genre
        WHERE genre.name = :segment_value
        GROUP BY track.name
        ORDER BY metric DESC
        LIMIT 20
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "find_entity_paths", "arguments": {"concept_a": "Customer", "concept_b": "Genre"}}]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "get_modeled_sql_recipe",
                            "arguments": {
                                "recipe": "segmented_aggregate",
                                "root_model": "Customer",
                                "link_path": ["invoices", "lines", "track", "genre"],
                                "evidence_plan": {
                                    "root_grain": "Customer",
                                    "final_projection_aliases": ["segment_value", "metric"],
                                    "filters": [],
                                    "result_shape": "bounded_rows",
                                },
                            },
                        }
                    ]
                ),
            )
        if len(requests) == 3:
            recipe = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert recipe["data"]["stages"][0]["name"] == "identify_segments"
            assert recipe["data"]["stages"][0]["max_result_rows"] == 10
            assert recipe["data"]["stages"][1]["max_segments"] == 3
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 4:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 5:
            aggregate = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert len(aggregate["data"]["items"]) <= 10
            selected_segments.append(aggregate["data"]["items"][0]["segment_value"])
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": drill_down_sql,
                                "parameters": {"segment_value": selected_segments[0]},
                            },
                        }
                    ]
                ),
            )
        if len(requests) == 6:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": drill_down_sql,
                                "parameters": {"segment_value": selected_segments[0]},
                            },
                        }
                    ]
                ),
            )
        drill_down = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert len(drill_down["data"]["items"]) <= 20
        return httpx.Response(200, json=_content_response("Rock is the leading segment."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("Which music segments lead customer spending?")

    assert answer == "Rock is the leading segment."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [(payload["name"], payload["arguments"].get("mode")) for payload in started] == [
        ("find_entity_paths", None),
        ("get_modeled_sql_recipe", None),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
    ]
    finished = [payload for kind, payload in events if kind == "tool_finished"]
    assert finished[2]["service_events"] == []
    assert len(finished[3]["service_events"]) == 1
    assert finished[4]["service_events"] == []
    assert len(finished[5]["service_events"]) == 1


def test_root_measure_recipe_counts_an_invoice_once_per_related_group(service) -> None:
    """Repeated line items in one genre must not multiply a root Invoice total."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    query_sql: str | None = None
    parameters = {"invoice_id": 1}

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal query_sql
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Invoice", "concept_b": "Genre"},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Invoice",
                    "link_path": ["lines", "track", "genre"],
                    "evidence_plan": {
                        "root_grain": "Invoice",
                        "final_projection_aliases": ["group_value", "metric"],
                        "filters": [{"property": "invoice_id", "operator": "=", "parameter": "invoice_id"}],
                        "result_shape": "bounded_rows",
                    },
                },
            }]))
        if len(requests) == 3:
            recipe = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )["data"]
            template = recipe["path_context"]["fanout"]["root_measure_preaggregation_template"]
            query_sql = (
                template.replace("<root_key_property>", "invoice_id")
                .replace("<root_measure_property>", "total")
                .replace("<group_alias>", "genre")
                .replace("<group_property>", "name")
                .replace(
                    "  GROUP BY invoice.invoice_id, genre.name\n",
                    "  WHERE invoice.invoice_id = :invoice_id\n"
                    "  GROUP BY invoice.invoice_id, genre.name\n",
                    1,
                )
            )
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": query_sql, "parameters": parameters},
            }]))
        if len(requests) == 4:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": query_sql, "parameters": parameters},
            }]))
        result = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert result["ok"] is True
        assert len(result["data"]["items"]) == 1
        assert result["data"]["items"][0]["group_value"] == "Rock"
        assert Decimal(str(result["data"]["items"][0]["metric"])) == Decimal("1.98")
        return httpx.Response(200, json=_content_response("Rock receives the invoice total once."))

    answer = DemoAgent(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    ).run("For invoice 1, group its whole total by the genres on its lines.")

    assert answer == "Rock receives the invoice total once."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [(payload["name"], payload["arguments"].get("mode")) for payload in started] == [
        ("find_entity_paths", None),
        ("get_modeled_sql_recipe", None),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
    ]


def test_multi_model_aggregate_requires_path_and_recipe_before_final_evidence(service) -> None:
    """The Reference Agent must plan a cross-Model aggregate before executing it."""
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []
    sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 2:
            blocked = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert blocked["ok"] is False
            assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"
            assert blocked["error"]["repair"]["analytical_recovery"] == {
                "models": ["Customer", "Invoice"],
                "shape": "ranking",
                "required_tools": ["find_entity_paths", "get_modeled_sql_recipe"],
            }
            directives = [
                message["content"]
                for message in body["messages"]
                if message["role"] == "user"
            ]
            assert any("Analytical recovery is required" in directive for directive in directives)
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "find_entity_paths", "arguments": {"concept_a": "Customer", "concept_b": "Invoice"}}]
                ),
            )
        if len(requests) == 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{
                        "name": "get_modeled_sql_recipe",
                        "arguments": {
                            "recipe": "multi_model_aggregate",
                            "root_model": "Customer",
                            "link_path": ["invoices"],
                            "evidence_plan": {
                                "root_grain": "Customer",
                                "final_projection_aliases": ["country", "sales"],
                                "filters": [],
                                "result_shape": "bounded_rows",
                            },
                        },
                    }]
                ),
            )
        if len(requests) == 4:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{
                        "name": "query_abox",
                        "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
                    }]
                ),
            )
        if len(requests) == 5:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["ok"] is True
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        result = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert result["ok"] is True
        assert result["data"]["metadata"]["columns"] == [
            {"name": "country", "type": "string"},
            {"name": "sales", "type": "decimal"},
        ]
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == "United States has the highest sales."
    assert agent.last_outcome == "answer"
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("query_abox", False),
        ("find_entity_paths", True),
        ("get_modeled_sql_recipe", True),
        ("query_abox", True),
        ("query_abox", True),
    ]
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["name"] for payload in started] == [
        "query_abox",
        "find_entity_paths",
        "get_modeled_sql_recipe",
        "query_abox",
        "query_abox",
    ]
    planning_tools = {"find_entity_paths", "get_modeled_sql_recipe"}
    requested_planning_tools = [
        (call["id"], call["name"])
        for kind, payload in events
        if kind == "llm_tool_calls"
        for call in payload["calls"]
        if call["name"] in planning_tools
    ]
    started_planning_tools = [
        (payload["call_id"], payload["name"])
        for payload in started
        if payload["name"] in planning_tools
    ]
    assert started_planning_tools == requested_planning_tools


def test_invalid_explicit_analytical_validation_never_reaches_query_service(service) -> None:
    """A final projection outside the evidence plan is rejected before validation."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country,
               customer.customer_id AS diagnostic_customer_id,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country, customer.customer_id
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": {
                        "root_grain": "Customer",
                        "final_projection_aliases": ["country", "sales"],
                        "filters": [],
                        "result_shape": "bounded_rows",
                    },
                },
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
            }]))
        blocked = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"
        return httpx.Response(200, json=_content_response("The query needs a narrower projection."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"
    guarded_query = [
        payload
        for kind, payload in events
        if kind == "tool_finished" and payload["name"] == "query_abox"
    ]
    assert len(guarded_query) == 1
    assert guarded_query[0]["service_events"] == []


def test_analytical_plan_recovery_does_not_accept_prose_without_evidence(service) -> None:
    """A prose-only response cannot bypass an unresolved analytical recovery."""
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        assert any(
            message["role"] == "user" and "Analytical recovery is required" in message["content"]
            for message in body["messages"]
        )
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which customer countries have the highest sales?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"


def test_analytical_plan_recovery_rejects_unrelated_planning_evidence(service) -> None:
    """Planning a different public route cannot unlock prose for the rejected route."""
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Artist", "concept_b": "Album"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Artist",
                    "link_path": ["albums"],
                    "evidence_plan": {
                        "root_grain": "Artist",
                        "final_projection_aliases": ["artist_name", "album_count"],
                        "filters": [],
                        "result_shape": "bounded_rows",
                    },
                },
            }]))
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which customer countries have the highest sales?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"


def test_analytical_plan_recovery_accepts_an_equivalent_re_rooted_public_path(service) -> None:
    """A valid inverse traversal of the same Link graph completes plan recovery."""
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []
    rejected_sql = """
        SELECT customer.country AS country,
               SUM(invoice_line.quantity) AS units
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        JOIN InvoiceLine AS invoice_line ON invoice.lines = invoice_line
        GROUP BY customer.country
        ORDER BY units DESC
        LIMIT 10
    """
    recovered_sql = """
        SELECT customer.country AS country,
               SUM(invoice_line.quantity) AS units
        FROM InvoiceLine AS invoice_line
        JOIN Invoice AS invoice ON invoice_line.invoice = invoice
        JOIN Customer AS customer ON invoice.customer = customer
        GROUP BY customer.country
        ORDER BY units DESC
        LIMIT 10
    """
    evidence_plan = {
        "root_grain": "InvoiceLine",
        "final_projection_aliases": ["country", "units"],
        "filters": [],
        "result_shape": "bounded_rows",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": rejected_sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "InvoiceLine", "concept_b": "Customer"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "InvoiceLine",
                    "link_path": ["invoice", "customer"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) in {4, 5}:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": recovered_sql, "parameters": {}},
            }]))
        return httpx.Response(200, json=_content_response("The recovered route is valid."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the most purchased units?") == (
        "The recovered route is valid."
    )
    assert agent.last_outcome == "answer"
    recovered_query_starts = [
        payload
        for kind, payload in events
        if kind == "tool_started"
        and payload["name"] == "query_abox"
        and payload["arguments"]["sql"] == recovered_sql
    ]
    assert [payload["arguments"]["mode"] for payload in recovered_query_starts] == [
        "validate",
        "execute",
    ]


def test_analytical_plan_recovery_rejects_a_different_link_with_the_same_models() -> None:
    """Recovery cannot equate business Links merely because their Models coincide."""
    from oda.abox.modeled_sql.catalog import Navigation, SemanticCatalog
    from oda.agent.tool_runner import _AnalyticalPlanController, _AnalyticalRoute, _RepairController

    catalog = SemanticCatalog(
        snapshot_hash="test",
        models=(),
        navigations=(
            Navigation(
                "purchases", "Customer", "Invoice", "Purchase invoices", (), False, None, None
            ),
            Navigation(
                "refunds", "Customer", "Invoice", "Refund invoices", (), False, None, None
            ),
        ),
        join_templates=(),
    )
    purchases = _AnalyticalRoute(
        "Customer", frozenset({"Customer", "Invoice"}), (("Customer", "purchases", "Invoice"),)
    )
    refunds = _AnalyticalRoute(
        "Customer", frozenset({"Customer", "Invoice"}), (("Customer", "refunds", "Invoice"),)
    )

    controller = _RepairController(catalog)

    assert not _AnalyticalPlanController._matches(purchases, refunds)
    assert not controller._matches_recovery_route(purchases, refunds)  # noqa: SLF001 - exercise recovery gate


def test_analytical_plan_recovery_accepts_bird_financial_re_rooted_link_graph() -> None:
    """BIRD #100's branched Client route can recover through Account."""
    from oda.abox.modeled_sql.catalog import compile_semantic_catalog
    from oda.agent.tool_runner import _AnalyticalPlanController, _AnalyticalRoute, _RepairController

    catalog = compile_semantic_catalog(
        load_tbox("examples/bird-mini/financial/tbox.yaml"), "bird-financial-test"
    )
    client_route = _AnalyticalRoute(
        "Client",
        frozenset({"Account", "AccountAuthorization", "Client", "District"}),
        (
            ("Client", "home_district", "District"),
            ("Client", "account_authorizations", "AccountAuthorization"),
            ("AccountAuthorization", "account", "Account"),
        ),
    )
    account_route = _AnalyticalRoute(
        "Account",
        frozenset({"Account", "AccountAuthorization", "Client", "District"}),
        (
            ("Account", "account_authorizations", "AccountAuthorization"),
            ("AccountAuthorization", "client", "Client"),
            ("Client", "home_district", "District"),
        ),
    )
    missing_link_route = _AnalyticalRoute(
        "Client",
        client_route.models,
        client_route.hops[:-1],
    )
    extra_link_route = _AnalyticalRoute(
        "Account",
        account_route.models,
        account_route.hops
        + (("District", "residents", "Client"),),
    )

    controller = _RepairController(catalog)

    assert not _AnalyticalPlanController._matches(client_route, account_route)
    assert controller._matches_recovery_route(client_route, account_route)  # noqa: SLF001 - exercise recovery gate
    assert not controller._matches_recovery_route(client_route, missing_link_route)  # noqa: SLF001 - exercise relationship subset rejection
    assert not controller._matches_recovery_route(client_route, extra_link_route)  # noqa: SLF001 - exercise relationship superset rejection


def test_analytical_plan_recovery_requires_the_recipe_route_to_be_discovered() -> None:
    """An equivalent recipe route cannot substitute for the returned public path."""
    from oda.abox.modeled_sql.catalog import compile_semantic_catalog
    from oda.agent.tool_runner import _AnalyticalPlanRecovery, _AnalyticalRoute, _RepairController

    catalog = compile_semantic_catalog(
        load_tbox("examples/bird-mini/financial/tbox.yaml"), "bird-financial-test"
    )
    rejected_route = _AnalyticalRoute(
        "Client",
        frozenset({"Account", "AccountAuthorization", "Client", "District"}),
        (
            ("Client", "home_district", "District"),
            ("Client", "account_authorizations", "AccountAuthorization"),
            ("AccountAuthorization", "account", "Account"),
        ),
    )
    discovered_route = _AnalyticalRoute(
        "Account",
        rejected_route.models,
        (
            ("Account", "account_authorizations", "AccountAuthorization"),
            ("AccountAuthorization", "client", "Client"),
            ("Client", "home_district", "District"),
        ),
    )
    undiscovered_route = _AnalyticalRoute(
        "District",
        rejected_route.models,
        (
            ("District", "residents", "Client"),
            ("Client", "account_authorizations", "AccountAuthorization"),
            ("AccountAuthorization", "account", "Account"),
        ),
    )
    controller = _RepairController(catalog)
    controller._analytical_plan_recovery = _AnalyticalPlanRecovery(  # noqa: SLF001 - seed pending recovery
        route=rejected_route,
        models=tuple(sorted(rejected_route.models)),
        shape="aggregate",
    )

    controller.observe(
        "find_entity_paths",
        {"concept_a": "Account", "concept_b": "District"},
        {"ok": True, "data": {"paths": [{"hops": [
            {"from": source, "link": link, "to": target}
            for source, link, target in discovered_route.hops
        ]}]}},
    )
    controller.observe(
        "get_modeled_sql_recipe",
        {
            "recipe": "multi_model_aggregate",
            "root_model": "District",
            "link_path": [hop[1] for hop in undiscovered_route.hops],
            "evidence_plan": {
                "root_grain": "District",
                "final_projection_aliases": ["district_name", "account_count"],
                "filters": [],
                "result_shape": "bounded_rows",
            },
        },
        {"ok": True, "data": {"path_context": {"hops": [
            {"from": source, "link": link, "to": target}
            for source, link, target in undiscovered_route.hops
        ]}}},
    )

    assert controller.analytical_plan_recovery_task() is not None


def test_analytical_plan_recovery_requires_a_valid_evidence_plan(service) -> None:
    """A matching recipe without a final evidence contract cannot unlock prose."""
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                },
            }]))
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which customer countries have the highest sales?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"


def test_analytical_plan_failure_blocks_route_changes_until_regrounding(service) -> None:
    """A plan failure must block another analytical route until it is re-grounded."""
    requests: list[dict] = []
    first_sql = """
        SELECT customer.country AS country,
               SUM(invoice_line.quantity) AS units
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        JOIN InvoiceLine AS invoice_line ON invoice.invoice_lines = invoice_line
        GROUP BY customer.country
        ORDER BY units DESC
        LIMIT 10
    """
    second_sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": first_sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 2:
            first_failure = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert first_failure["error"]["details"]["repair_class"] == "analytical_plan_required"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": second_sql, "parameters": {}}}]
                ),
            )
        second_failure = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert second_failure["error"]["code"] == "repair_guard"
        return httpx.Response(200, json=_content_response("Recovery is required before another analysis."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which countries lead customer activity?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("query_abox", False),
        ("query_abox", False),
    ]


def test_analytical_plan_failure_blocks_later_calls_in_the_same_response(service) -> None:
    """A batched response cannot spend several calls on unplanned analyses."""
    first_sql = """
        SELECT customer.country AS country,
               SUM(invoice_line.quantity) AS units
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        JOIN InvoiceLine AS invoice_line ON invoice.invoice_lines = invoice_line
        GROUP BY customer.country
        ORDER BY units DESC
        LIMIT 10
    """
    second_sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        tool_messages = [message for message in body["messages"] if message["role"] == "tool"]
        if not tool_messages:
            return httpx.Response(
                200,
                json=_tool_call_response([
                    {"name": "query_abox", "arguments": {"sql": first_sql, "parameters": {}}},
                    {"name": "query_abox", "arguments": {"sql": second_sql, "parameters": {}}},
                ]),
            )
        first_failure, second_failure = [json.loads(message["content"]) for message in tool_messages[-2:]]
        assert first_failure["error"]["details"]["repair_class"] == "analytical_plan_required"
        assert second_failure["error"]["code"] == "repair_guard"
        return httpx.Response(200, json=_content_response("Recovery is required before another analysis."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which countries lead customer activity?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("query_abox", False),
        ("query_abox", False),
    ]


def test_cross_model_scalar_percentage_uses_planned_final_evidence(service) -> None:
    """A scalar percentage follows public planning through preflight and execution."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT 100.0 * SUM(CASE WHEN invoice.total >= :minimum_total THEN 1 ELSE 0 END)
               / NULLIF(COUNT(invoice.invoice_id), 0) AS percentage
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
    """
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["percentage"],
        "filters": [],
        "result_shape": "scalar",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "find_entity_paths", "arguments": {"concept_a": "Customer", "concept_b": "Invoice"}}]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{
                        "name": "get_modeled_sql_recipe",
                        "arguments": {
                            "recipe": "multi_model_aggregate",
                            "root_model": "Customer",
                            "link_path": ["invoices"],
                            "evidence_plan": evidence_plan,
                        },
                    }]
                ),
            )
        if len(requests) == 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {"minimum_total": 10}}}]
                ),
            )
        if len(requests) == 4:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["ok"] is True
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {"minimum_total": 10}}}]
                ),
            )
        result = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert result["ok"] is True
        assert result["data"]["metadata"]["columns"] == [
            {"name": "percentage", "type": "decimal"},
        ]
        assert result["data"]["items"] == [
            {"percentage": 15.533980582524272},
        ]
        return httpx.Response(200, json=_content_response("All qualifying invoices are included."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("What percentage of invoices meet the minimum total?") == (
        "All qualifying invoices are included."
    )
    assert agent.last_outcome == "answer"
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [(payload["name"], payload["arguments"].get("mode")) for payload in started] == [
        ("find_entity_paths", None),
        ("get_modeled_sql_recipe", None),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
    ]


def test_cte_cross_model_aggregate_requires_its_own_analytical_plan(service) -> None:
    """A CTE changes query shape, not the public route required for evidence."""
    requests: list[dict] = []
    sql = """
        WITH country_sales AS (
          SELECT customer.country AS country,
                 SUM(invoice.total) AS sales
          FROM Customer AS customer
          JOIN Invoice AS invoice ON customer.invoices = invoice
          GROUP BY customer.country
        )
        SELECT country_sales.country AS country,
               country_sales.sales AS sales
        FROM country_sales AS country_sales
        ORDER BY country_sales.sales DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            blocked = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": {
                        "root_grain": "Customer",
                        "final_projection_aliases": ["country", "sales"],
                        "filters": [],
                        "result_shape": "bounded_rows",
                    },
                },
            }]))
        if len(requests) < 6:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        return httpx.Response(200, json=_content_response("United States leads sales."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which countries lead sales?") == "United States leads sales."
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("query_abox", False),
        ("find_entity_paths", True),
        ("get_modeled_sql_recipe", True),
        ("query_abox", True),
        ("query_abox", True),
    ]


def test_analytical_plan_does_not_unlock_an_unrelated_model_route(service) -> None:
    """A discovered Customer route must not authorize an Artist aggregate."""
    requests: list[dict] = []
    sql = """
        SELECT artist.name AS artist_name,
               COUNT(album.album_id) AS album_count
        FROM Artist AS artist
        JOIN Album AS album ON artist.albums = album
        GROUP BY artist.name
        ORDER BY album_count DESC
        LIMIT 10
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": {
                        "root_grain": "Customer",
                        "final_projection_aliases": ["country", "sales"],
                        "filters": [],
                        "result_shape": "bounded_rows",
                    },
                },
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        blocked = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"
        return httpx.Response(200, json=_content_response("Need the Artist-to-Album route."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which artists have the most albums?") == (
        "The analysis could not be completed because the required analytical recovery did not complete."
    )
    assert agent.last_outcome == "incomplete_evidence"
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("find_entity_paths", True),
        ("get_modeled_sql_recipe", True),
        ("query_abox", False),
    ]


def test_analytical_plan_accepts_a_declared_link_regardless_of_sql_table_order(service) -> None:
    """A Link source may appear on either side of the SQL JOIN."""
    from oda.agent.tool_runner import _AnalyticalPlanController, _AnalyticalRoute, _EvidencePlan

    controller = _AnalyticalPlanController(service.semantic_catalog)
    route = _AnalyticalRoute(
        "Customer",
        frozenset({"Customer", "Invoice"}),
        (("Customer", "invoices", "Invoice"),),
    )
    controller._evidence_plans.add(  # noqa: SLF001 - regression-test the execution guard state
        _EvidencePlan(route, ("country", "sales"), (), "bounded_rows")
    )
    sql = """
        SELECT customer.country AS country,
               SUM(invoice.total) AS sales
        FROM Invoice AS invoice
        JOIN Customer AS customer ON customer.invoices = invoice
        GROUP BY customer.country
        LIMIT 10
    """

    assert controller.guard("query_abox", {"sql": sql}) is None


@pytest.mark.parametrize("quantifier", ["EXISTS", "NOT EXISTS"])
def test_analytical_route_includes_a_correlated_subquery_link(
    berka_catalog, quantifier: str
) -> None:
    """A public Link in a correlated subquery completes the analytical route."""
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = f"""
        SELECT COUNT(*) AS client_count
        FROM Client AS client
        WHERE {quantifier} (
            SELECT 1
            FROM AccountAuthorization AS account_authorization
            WHERE client.account_authorizations = account_authorization
        )
    """

    route = _AnalyticalPlanController(berka_catalog)._analytical_query_route(sql)

    assert route is not None
    assert route.models == frozenset({"Client", "AccountAuthorization"})
    assert route.hops == (("Client", "account_authorizations", "AccountAuthorization"),)


def test_analytical_route_combines_join_and_correlated_links_without_scalar_filters(
    berka_catalog,
) -> None:
    """Only public Links, not scalar predicates, become a complete route graph."""
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = """
        SELECT COUNT(*) AS client_count
        FROM Client AS client
        JOIN District AS district ON client.home_district = district
        WHERE client.birth_date < CAST(:born_before AS DATE)
          AND EXISTS (
              SELECT 1
              FROM AccountAuthorization AS account_authorization
              WHERE client.account_authorizations = account_authorization
                AND client.account_authorizations = account_authorization
                AND account_authorization.authorization_id > :authorization_id
          )
    """

    route = _AnalyticalPlanController(berka_catalog)._analytical_query_route(sql)

    assert route is not None
    assert route.models == frozenset({"Client", "District", "AccountAuthorization"})
    assert route.hops == (
        ("Client", "home_district", "District"),
        ("Client", "account_authorizations", "AccountAuthorization"),
    )


@pytest.mark.parametrize("property_name", ["birth_date", "client_id"])
def test_analytical_route_ignores_scalar_alias_equalities(
    berka_catalog, property_name: str
) -> None:
    """A Model alias does not turn a scalar property into a public Link."""
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = f"""
        SELECT COUNT(*) AS client_count
        FROM Client AS client
        WHERE EXISTS (
            SELECT 1
            FROM AccountAuthorization AS account_authorization
            WHERE client.{property_name} = account_authorization
        )
    """

    route = _AnalyticalPlanController(berka_catalog)._analytical_query_route(sql)

    assert route is not None
    assert route.hops == ()


def test_analytical_route_resolves_nested_correlated_aliases_by_scope(berka_catalog) -> None:
    """A nested correlation may use its parent alias but no unrelated scope."""
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = """
        SELECT COUNT(*) AS client_count
        FROM Client AS client
        WHERE EXISTS (
            SELECT 1
            FROM AccountAuthorization AS account_authorization
            WHERE client.account_authorizations = account_authorization
              AND EXISTS (
                  SELECT 1
                  FROM Account AS account
                  WHERE account_authorization.account = account
              )
        )
    """

    route = _AnalyticalPlanController(berka_catalog)._analytical_query_route(sql)

    assert route is not None
    assert route.models == frozenset({"Client", "AccountAuthorization", "Account"})
    assert route.hops == (
        ("AccountAuthorization", "account", "Account"),
        ("Client", "account_authorizations", "AccountAuthorization"),
    )


def test_correlated_exists_route_allows_public_analytical_recovery(service) -> None:
    """A complete correlated route can be recovered through the normal public tools."""
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []
    rejected_sql = """
        SELECT COUNT(*) AS customer_count
        FROM Customer AS customer
        WHERE EXISTS (
            SELECT 1
            FROM Invoice AS invoice
            WHERE customer.invoices = invoice
        )
    """
    recovered_sql = """
        SELECT COUNT(DISTINCT customer.customer_id) AS customer_count
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
    """
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["customer_count"],
        "filters": [],
        "result_shape": "scalar",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": rejected_sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) in {4, 5}:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": recovered_sql, "parameters": {}},
            }]))
        return httpx.Response(200, json=_content_response("The correlated route recovered."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("How many customers have an invoice?") == "The correlated route recovered."
    assert agent.last_outcome == "answer"
    recovered_query_starts = [
        payload
        for kind, payload in events
        if kind == "tool_started"
        and payload["name"] == "query_abox"
        and payload["arguments"]["sql"] == recovered_sql
    ]
    assert [payload["arguments"]["mode"] for payload in recovered_query_starts] == [
        "validate",
        "execute",
    ]


def test_analytical_plan_rejects_an_extra_diagnostic_projection(service) -> None:
    """Only the plan's final output contract may reach executed evidence."""
    from oda.agent.tool_runner import _AnalyticalPlanController, _AnalyticalRoute, _EvidencePlan

    route = _AnalyticalRoute(
        "Customer",
        frozenset({"Customer", "Invoice"}),
        (("Customer", "invoices", "Invoice"),),
    )
    controller = _AnalyticalPlanController(service.semantic_catalog)
    controller._evidence_plans.add(  # noqa: SLF001 - regression-test the execution guard state
        _EvidencePlan(route, ("country", "sales"), (), "bounded_rows")
    )
    sql = """
        SELECT customer.country AS country,
               customer.customer_id AS diagnostic_customer_id,
               SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country, customer.customer_id
        LIMIT 10
    """

    blocked = controller.guard("query_abox", {"sql": sql})

    assert blocked is not None
    assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"


def test_cross_model_ratio_ranking_and_time_queries_require_an_analytical_plan(service) -> None:
    """Every supported analytical shape is gated before A-Box preflight or execution."""
    from oda.agent.tool_runner import _AnalyticalPlanController

    controller = _AnalyticalPlanController(service.semantic_catalog)
    statements = [
        """
            SELECT customer.country AS country, invoice.total / 100 AS ratio
            FROM Customer AS customer
            JOIN Invoice AS invoice ON customer.invoices = invoice
            LIMIT 10
        """,
        """
            SELECT customer.country AS country, invoice.total AS sales
            FROM Customer AS customer
            JOIN Invoice AS invoice ON customer.invoices = invoice
            ORDER BY sales DESC
            LIMIT 10
        """,
        """
            SELECT customer.country AS country,
                   EXTRACT(YEAR FROM invoice.invoice_date) AS year
            FROM Customer AS customer
            JOIN Invoice AS invoice ON customer.invoices = invoice
            LIMIT 10
        """,
    ]

    for sql in statements:
        blocked = controller.guard("query_abox", {"sql": sql})
        assert blocked is not None
        assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"


def test_bird_119_ordered_linked_rows_do_not_require_an_analytical_plan(berka_catalog) -> None:
    """A bounded row listing ordered by identity is not a ranking analysis."""
    from oda.agent.tool_runner import _AnalyticalPlanController, is_cross_model_analytical_query

    sql = (
        "SELECT account.account_id AS account_id, district.name AS district_name, "
        "district.region AS district_region FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district "
        "WHERE account.statement_frequency = :frequency "
        "AND account.opened_on >= CAST('1993-01-01' AS DATE) "
        "AND account.opened_on <= CAST('1993-12-31' AS DATE) "
        "ORDER BY account.account_id LIMIT 100"
    )

    blocked = _AnalyticalPlanController(berka_catalog).guard(
        "query_abox", {"sql": sql, "mode": "validate"}
    )

    assert blocked is None
    assert not is_cross_model_analytical_query(sql, berka_catalog)


@pytest.mark.parametrize("order_by", ["account.account_id", "account_id"])
def test_bird_119_year_filter_does_not_require_an_analytical_plan(
    berka_catalog, order_by: str
) -> None:
    from oda.agent.tool_runner import _AnalyticalPlanController, is_cross_model_analytical_query

    sql = (
        "SELECT account.account_id AS account_id, district.name AS district_name, "
        "district.region AS district_region FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district "
        "WHERE account.statement_frequency = :frequency "
        "AND EXTRACT(YEAR FROM account.opened_on) = :opened_year "
        f"ORDER BY {order_by} LIMIT 100"
    )

    blocked = _AnalyticalPlanController(berka_catalog).guard(
        "query_abox", {"sql": sql, "mode": "validate"}
    )

    assert blocked is None
    assert not is_cross_model_analytical_query(sql, berka_catalog)


def test_grounded_row_lookup_allows_bounded_multi_column_sort(berka_catalog) -> None:
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = (
        "SELECT account.account_id AS account_id, district.name AS district_name, "
        "district.region AS district_region FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district "
        "WHERE account.opened_on >= :from_date AND account.opened_on < :to_date "
        "AND account.statement_frequency = :statement_frequency "
        "ORDER BY district.region, district.name, account.account_id LIMIT 100"
    )
    hops = [{"from": "Account", "link": "servicing_district", "to": "District"}]
    controller = _AnalyticalPlanController(berka_catalog, row_list_requested=True)
    blocked_without_recipe = controller.guard("query_abox", {"sql": sql, "mode": "validate"})
    assert blocked_without_recipe is not None
    assert blocked_without_recipe["error"]["details"]["repair_class"] == "analytical_plan_required"

    controller.observe("find_entity_paths", {}, {
        "ok": True, "data": {"paths": [{"hops": hops}]},
    })
    controller.observe("get_modeled_sql_recipe", {
        "recipe": "row_lookup", "root_model": "Account", "link_path": ["servicing_district"],
    }, {"ok": True, "data": {"path_context": {"hops": hops}}})

    assert controller.guard("query_abox", {"sql": sql, "mode": "validate"}) is None
    assert controller._row_lookup_route(sql.rsplit(" LIMIT ", 1)[0]) is None
    aggregate_sql = (
        "SELECT district.region AS region, COUNT(account.account_id) AS account_count "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district GROUP BY district.region "
        "ORDER BY account_count DESC LIMIT 10"
    )
    blocked_aggregate = controller.guard(
        "query_abox", {"sql": aggregate_sql, "mode": "validate"}
    )
    assert blocked_aggregate is not None
    assert blocked_aggregate["error"]["details"]["repair_class"] == "analytical_plan_required"


@pytest.mark.parametrize("sql", [
    (
        "SELECT account.account_id AS account_id, district.name AS district_name "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district "
        "ORDER BY account.opened_on ASC LIMIT 10"
    ),
    (
        "SELECT account.account_id AS account_id, "
        "EXTRACT(YEAR FROM account.opened_on) AS opened_year, "
        "district.name AS district_name FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district LIMIT 10"
    ),
])
def test_cross_model_business_sort_and_time_projection_require_an_analytical_plan(
    berka_catalog, sql: str
) -> None:
    from oda.agent.tool_runner import _AnalyticalPlanController, is_cross_model_analytical_query

    blocked = _AnalyticalPlanController(berka_catalog).guard(
        "query_abox", {"sql": sql, "mode": "validate"}
    )

    assert blocked is not None
    assert blocked["error"]["details"]["repair_class"] == "analytical_plan_required"
    assert is_cross_model_analytical_query(sql, berka_catalog)


def test_single_model_aggregate_does_not_require_an_analytical_path_plan(service) -> None:
    """A bounded aggregate over one Semantic Model retains the ordinary query flow."""
    requests: list[dict] = []
    sql = """
        SELECT SUM(invoice.total) AS sales
        FROM Invoice AS invoice
        LIMIT 1
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) < 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("Customer 1 has the highest sales."))

    agent = DemoAgent(service, _chat_client(handler))

    assert agent.run("Which customer has the highest sales?") == "Customer 1 has the highest sales."
    assert [(attempt["tool"], attempt["ok"]) for attempt in agent.last_attempts] == [
        ("query_abox", True),
        ("query_abox", True),
    ]


def test_truncated_evidence_gets_a_complete_bounded_recovery_before_answer(service, monkeypatch) -> None:
    """A final-budget truncated read receives a bounded recovery transaction."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    exploratory_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 100"
    bounded_sql = "SELECT COUNT(i.invoice_id) AS invoice_count FROM Invoice AS i"
    _force_response_budget_truncation(service, monkeypatch, exploratory_sql)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": exploratory_sql, "parameters": {}}}]
                ),
            )
        if len(requests) <= 4:
            assert body.get("tools")
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": bounded_sql, "parameters": {}}}]
                ),
            )
        assert "tools" not in body
        return httpx.Response(200, json=_content_response("The complete count is available."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=2,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("How many invoices are there?") == "The complete count is available."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == [
        "validate", "execute", "validate", "execute",
    ]


def test_truncated_evidence_never_returns_an_unverified_final_answer(service, monkeypatch) -> None:
    """An exhausted recovery budget reports incomplete evidence instead of an answer."""
    exploratory_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 100"
    _force_response_budget_truncation(service, monkeypatch, exploratory_sql)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": exploratory_sql, "parameters": {}}}]
                ),
            )
        assert json.loads(request.content).get("tools")
        return httpx.Response(200, json=_content_response("There are 412 invoices."))

    agent = DemoAgent(service, _chat_client(handler), max_turns=2)

    assert agent.run("How many invoices are there?") == (
        "The analysis could not be completed because the available evidence result was truncated."
    )
    assert agent.last_outcome == "incomplete_evidence"


def test_truncated_evidence_rejects_a_complete_but_unbounded_recovery(service, monkeypatch) -> None:
    """A recovery read must be analytical, not merely a non-truncated row lookup."""
    exploratory_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 100"
    row_lookup_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    _force_response_budget_truncation(service, monkeypatch, exploratory_sql)
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        sql = exploratory_sql if calls <= 2 else row_lookup_sql
        if calls <= 4:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("Invoice 1 exists."))

    agent = DemoAgent(service, _chat_client(handler), max_turns=2)

    assert agent.run("How many invoices are there?") == (
        "The analysis could not be completed because the available evidence result was truncated."
    )
    assert agent.last_outcome == "incomplete_evidence"


def test_truncation_recovery_distinguishes_authored_limit_from_response_budget() -> None:
    """Only a service budget cap makes an authored bounded query incomplete."""
    from oda.agent.tool_runner import _TruncationController

    query = {
        "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 1",
        "mode": "execute",
    }
    authored_limit = _TruncationController()
    authored_limit.observe(
        "query_abox",
        query,
        {"ok": True, "data": {"truncated": True, "metadata": {"effective_limit": 1, "truncation_reasons": ["row_limit"]}}},
    )
    response_budget = _TruncationController()
    response_budget.observe(
        "query_abox",
        query,
        {"ok": True, "data": {"truncated": True, "metadata": {"effective_limit": 1, "truncation_reasons": ["response_bytes"]}}},
    )

    assert authored_limit.pending is False
    assert response_budget.pending is True
    assert not _TruncationController._is_bounded_analysis(
        "SELECT grouped.count FROM ("
        "SELECT i.customer_id AS customer_id, COUNT(*) AS count "
        "FROM Invoice AS i GROUP BY i.customer_id"
        ") AS grouped"
    )



def test_prompt_does_not_expose_verify_tool() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "verify" not in {t["function"]["name"] for t in TOOL_SPECS}
    assert "call verify" not in SYSTEM_PROMPT
    assert "verify individual workflow step DSLs" not in SYSTEM_PROMPT


def test_prompt_guides_modeled_sql_after_semantic_discovery() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "Modeled SQL" in SYSTEM_PROMPT
    assert "parameters object" in SYSTEM_PROMPT
    assert "source.link = target_alias" in SYSTEM_PROMPT
    assert "query_context" in SYSTEM_PROMPT
    assert "evidence_requirements" in SYSTEM_PROMPT
    assert "non-recursive CTE" in SYSTEM_PROMPT
    assert "segmented_aggregate" in SYSTEM_PROMPT
    assert "Before A-Box execution, preflight" in SYSTEM_PROMPT


def test_prompt_constrains_query_and_reasoning_to_ontology_paths() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    for snippet in (
        "identify the exact ordered public Link path",
        "Never infer a join from similar Property names",
        "constraint on factual relationship claims, not only on SQL joins",
        "does not establish a relationship to another",
        "current ontology does not establish that relationship",
        "distinguish those derivations from ontology facts",
    ):
        assert snippet in SYSTEM_PROMPT


def test_prompt_names_portable_aggregate_temporal_and_dialect_repair_forms() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    for snippet in ("COUNT(*)", "EXTRACT(YEAR FROM", "SUBSTRING", "SUBSTR", "VARCHAR"):
        assert snippet in SYSTEM_PROMPT


def test_prompt_guides_rule_discovery_and_semantic_context() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "Object Types and Rules" in SYSTEM_PROMPT
    assert "call get_ontology_entity and use its definition as business context" in SYSTEM_PROMPT
    assert "a recalled Rule is not a data match" in SYSTEM_PROMPT


def test_prompt_requires_multi_question_answers_to_cover_each_subgoal() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "Sub-goals" in SYSTEM_PROMPT
    assert "Do not answer only the first sub-goal" in SYSTEM_PROMPT
    assert "cover every sub-goal" in SYSTEM_PROMPT


def test_multi_question_turn_does_not_add_local_subgoal_checklist(service) -> None:

    seen_messages: list[list[dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen_messages.append(body["messages"])
        return httpx.Response(200, json=_content_response("answered both"))

    conversation = Conversation(service, _chat_client(handler))
    answer = conversation.ask("卖的最好的唱片是哪个？主要购买客群是什么？")

    assert answer == "answered both"
    guidance = [
        message["content"]
        for message in seen_messages[0]
        if message["role"] == "system"
        and "the user's request contains multiple sub-goals" in message["content"]
    ]
    assert guidance == []
    assert [message["role"] for message in seen_messages[0]] == ["system", "user"]


def test_query_abox_rejects_the_retired_structured_wrapper(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "query_abox",
        {"query": {"select": "Track"}},
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert "Modeled SQL" in result["error"]["hint"]


def test_agent_recalls_then_answers(service) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200, json=_tool_call_response([{"name": "find_ontology_entities", "arguments": {"query": "bill"}}])
            )
        # second call must carry the tool result as a tool message
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert tool_msgs and "Invoice" in tool_msgs[0]["content"]
        return httpx.Response(200, json=_content_response("It's the Invoice."))

    agent = DemoAgent(service, _chat_client(handler))
    answer = agent.run("what is a bill?")
    assert answer == "It's the Invoice."


def test_chat_trace_omits_system_prompt_and_decodes_embedded_json(service) -> None:

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}]
                ),
            )
        return httpx.Response(200, json=_content_response("invoice"))

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("what is an invoice?") == "invoice"

    chat_requests = [payload for kind, payload in events if kind == "chat_request"]
    assert chat_requests[0]["system_messages_omitted"] == 1
    assert all(message["role"] != "system" for message in chat_requests[0]["messages"])
    follow_up = chat_requests[1]["messages"]
    assistant = next(message for message in follow_up if message["role"] == "assistant")
    tool = next(message for message in follow_up if message["role"] == "tool")
    assert assistant["tool_calls"][0]["function"]["arguments"] == {"concept": "Invoice"}
    assert isinstance(tool["content"], dict)


def test_raw_recall_type_error_is_a_structured_validation_error(service) -> None:
    from oda.agent.tool_runner import _run_tool

    outcome = _run_tool(
        service, "find_ontology_entities", {"query": "bill", "top_k": "many"}
    )
    assert outcome["ok"] is False
    assert outcome["error"]["code"] == "validation_error"
    assert "Retry find_ontology_entities" in outcome["error"]["hint"]
    assert "top_k" in outcome["error"]["hint"]
    assert "integer" in outcome["error"]["hint"]


def test_demo_runner_normalizes_arguments_with_the_canonical_contract() -> None:
    from oda.agent.tool_runner import _run_tool

    class Service:
        def recall(self, query, **kwargs):
            assert query == "bill"
            assert kwargs["top_k"] == 4
            return {"cards": []}

    assert _run_tool(Service(), "find_ontology_entities", {"query": "bill", "top_k": "4"}) == {
        "ok": True,
        "data": {"cards": []},
    }


@pytest.mark.parametrize(
    ("tool", "arguments", "expected_hint_parts"),
    [
        (
            "inspect_abox",
            {"mode": "sample", "concept": "Customer", "limit": "many"},
            ["Retry inspect_abox", "limit", "integer"],
        ),
        (
            "inspect_abox",
            {"mode": "values", "concept": "Customer", "property": "country", "limit": "many"},
            ["Retry inspect_abox", "limit", "integer"],
        ),
        (
            "query_abox",
            {"query": {"select": "Invoice"}},
            ["Modeled SQL", "parameters object"],
        ),
    ],
)
def test_validation_errors_include_actionable_repair_hints(
    service, tool, arguments, expected_hint_parts
) -> None:
    from oda.agent.tool_runner import _run_tool

    outcome = _run_tool(service, tool, arguments)

    assert outcome["ok"] is False
    assert outcome["error"]["code"] == "validation_error"
    hint = outcome["error"]["hint"]
    for expected in expected_hint_parts:
        assert expected in hint


def test_multiple_tool_calls_in_one_turn(service) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}},
                        {"name": "list_ontology_entities", "arguments": {"include_domains": True}},
                    ],
                    call_id="call_1",
                ),
            )
        # two tool messages for the two calls
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert len(tool_msgs) == 2
        return httpx.Response(200, json=_content_response("done"))

    assert DemoAgent(service, _chat_client(handler)).run("inspect") == "done"


def test_tool_error_is_fed_back_as_data(service) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert '"validation_error"' in tool_msgs[0]["content"]
        return httpx.Response(200, json=_content_response("concept not found"))

    assert DemoAgent(service, _chat_client(handler)).run("find Nope") == "concept not found"


@pytest.mark.parametrize(
    ("sql", "repair_class"),
    [
        (
            "SELECT i.nope AS nope FROM Invoice AS i LIMIT 1",
            "public_property_required",
        ),
        (
            "SELECT i.invoice_id FROM Invoice AS i LIMIT 1",
            "projection_alias_required",
        ),
    ],
)
def test_unvalidated_query_execution_is_static_preflight_only(service, sql, repair_class) -> None:
    """The Reference Agent must not read the A-Box for static authoring failures."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        tool_result = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert tool_result["error"]["details"]["repair_class"] == repair_class
        return httpx.Response(200, json=_content_response("The query needs correction."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("analyse invoices")

    assert answer == "The query needs correction."
    started = next(payload for kind, payload in events if kind == "tool_started")
    assert started["arguments"]["mode"] == "validate"
    finished = next(payload for kind, payload in events if kind == "tool_finished")
    assert finished["result"]["error"]["details"]["repair_class"] == repair_class
    assert finished["service_events"] == []


def test_simple_property_correction_is_not_blocked_as_analytical_recovery(service) -> None:
    """A local public-Property correction remains a normal preflight-and-execute flow."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    invalid_sql = "SELECT i.nope AS nope FROM Invoice AS i LIMIT 1"
    corrected_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            sql = invalid_sql
        else:
            sql = corrected_sql
        if len(requests) <= 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("Invoice 1 is available."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("show one invoice")

    assert answer == "Invoice 1 is available."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "validate", "execute"]
    finished = [payload for kind, payload in events if kind == "tool_finished"]
    assert finished[0]["result"]["error"]["details"]["repair_class"] == "public_property_required"
    assert [payload["result"]["ok"] for payload in finished[1:]] == [True, True]


def test_expression_property_values_recovery_uses_stats_before_simple_evidence(service, monkeypatch) -> None:
    """An unsupported values profile is repaired through stats, not an analytical recipe."""
    from oda.errors import OdaError

    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = "SELECT SUM(i.total) AS total FROM Invoice AS i LIMIT 1"

    def values_unsupported(*_args, **_kwargs):
        raise OdaError(
            "validation_error",
            "values inspection is unsupported for an expression Property",
            hint="Use stats or sample instead.",
            details={"repair_class": "expression_property_values_unsupported"},
        )

    monkeypatch.setattr(service, "profile_property_values", values_unsupported)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "inspect_abox", "arguments": {"mode": "values", "concept": "Invoice", "property": "total"}}]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "inspect_abox", "arguments": {"mode": "stats", "concept": "Invoice", "property": "total"}}]
                ),
            )
        if len(requests) <= 4:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("The total is available."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("inspect invoice total")

    assert answer == "The total is available."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [(payload["name"], payload["arguments"].get("mode")) for payload in started] == [
        ("inspect_abox", "values"),
        ("inspect_abox", "stats"),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
    ]


def test_analytical_property_recovery_requires_and_accepts_its_own_route(service) -> None:
    """A corrected analytical query runs only after its matching public re-grounding."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }
    invalid_sql = """
        SELECT customer.nope AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.nope
        ORDER BY sales DESC
        LIMIT 10
    """
    corrected_sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """

    def path_call() -> dict:
        return {"name": "find_entity_paths", "arguments": {"concept_a": "Customer", "concept_b": "Invoice"}}

    def recipe_call() -> dict:
        return {
            "name": "get_modeled_sql_recipe",
            "arguments": {
                "recipe": "multi_model_aggregate",
                "root_model": "Customer",
                "link_path": ["invoices"],
                "evidence_plan": plan,
            },
        }

    def query_call(sql: str) -> dict:
        return {"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        calls = [path_call(), recipe_call(), query_call(invalid_sql), path_call(), recipe_call(), query_call(corrected_sql), query_call(corrected_sql)]
        if len(requests) <= len(calls):
            return httpx.Response(200, json=_tool_call_response([calls[len(requests) - 1]]))
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("Which customer countries have the highest sales?")

    assert answer == "United States has the highest sales."
    finished = [payload for kind, payload in events if kind == "tool_finished"]
    assert finished[2]["result"]["error"]["details"]["repair_class"] == "public_property_required"
    assert [payload["result"]["ok"] for payload in finished[3:]] == [True, True, True, True]
    query_starts = [payload for kind, payload in events if kind == "tool_started" and payload["name"] == "query_abox"]
    assert [payload["arguments"]["mode"] for payload in query_starts] == ["validate", "validate", "execute"]


def test_recovery_grounding_is_bound_to_the_failed_analytical_route() -> None:
    """A route recovered for another analysis cannot unlock the failed route."""
    from oda.agent.tool_runner import _RepairController

    failed_sql = """
        SELECT customer.nope AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.nope
        LIMIT 10
    """
    controller = _RepairController()
    controller.observe(
        "query_abox",
        {"sql": failed_sql, "parameters": {}, "mode": "validate"},
        {
            "ok": False,
            "error": {
                "code": "validation_error",
                "details": {"repair_class": "public_property_required"},
            },
        },
    )
    other_hops = [{"from": "Artist", "link": "albums", "to": "Album"}]
    controller.observe(
        "find_entity_paths",
        {"concept_a": "Artist", "concept_b": "Album"},
        {"ok": True, "data": {"paths": [{"hops": other_hops}]}},
    )
    controller.observe(
        "get_modeled_sql_recipe",
        {"recipe": "multi_model_aggregate", "root_model": "Artist", "link_path": ["albums"]},
        {"ok": True, "data": {"path_context": {"hops": other_hops}}},
    )

    blocked = controller.guard(
        "query_abox", {"sql": failed_sql, "parameters": {}, "mode": "validate"}
    )

    assert blocked is not None
    assert blocked["error"]["details"]["repair_class"] == "strategy_reset_required"


def test_scalar_percentage_evidence_plan_accepts_an_aliased_ratio(service) -> None:
    """A scalar percentage is an aggregate even when its top-level expression is an alias."""
    from oda.agent.tool_runner import _AnalyticalPlanController, _AnalyticalRoute, _EvidencePlan

    route = _AnalyticalRoute(
        "Customer",
        frozenset({"Customer", "Invoice"}),
        (("Customer", "invoices", "Invoice"),),
    )
    controller = _AnalyticalPlanController(service.semantic_catalog)
    controller._evidence_plans.add(  # noqa: SLF001 - exercise the execution-plan contract
        _EvidencePlan(route, ("percentage",), (), "scalar")
    )
    sql = """
        SELECT 100 * SUM(invoice.total) / SUM(invoice.total) AS percentage
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
    """

    assert controller.guard("query_abox", {"sql": sql}) is None


def test_matching_static_preflight_permits_one_abox_execution(service) -> None:
    """A valid preflight authorizes only the matching later execution request."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 2:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        execution = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert execution["data"]["items"] == [{"invoice_id": 1}]
        return httpx.Response(200, json=_content_response("Invoice 1 is available."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("show one invoice")

    assert answer == "Invoice 1 is available."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "execute"]
    finished = [payload for kind, payload in events if kind == "tool_finished"]
    assert finished[0]["service_events"] == []
    assert len(finished[1]["service_events"]) == 1


def test_final_turn_preflight_allows_one_matching_execute_extension(service) -> None:
    """A final-turn analytical preflight gets one exact evidence execution turn."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) == 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
            }]))
        if len(requests) == 5:
            assert any(
                message["role"] == "user" and "Execute the exact preflighted" in message["content"]
                for message in body["messages"]
            )
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=4,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "United States has the highest sales."
    )
    assert agent.last_outcome == "answer_after_turn_budget"
    query_modes = [
        payload["arguments"].get("mode", "execute")
        for kind, payload in events
        if kind == "tool_started"
        and payload["name"] == "query_abox"
        and payload["arguments"]["sql"] == sql
    ]
    assert query_modes[-2:] == ["validate", "execute"]


def test_final_turn_preflight_refusal_winds_down_without_execution(service) -> None:
    """Prose in the reserved turn is discarded in favor of an evidence-aware wind-down."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) == 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
            }]))
        if len(requests) == 5:
            assert any(
                message["role"] == "user" and "Execute the exact preflighted" in message["content"]
                for message in body["messages"]
            )
            return httpx.Response(200, json=_content_response("United States has the highest sales."))
        assert not body.get("tools")
        return httpx.Response(200, json=_content_response("The evidence query did not complete."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=4,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "The evidence query did not complete."
    )
    assert agent.last_outcome == "wound_down"
    assert len(requests) == 6
    query_events = [payload for kind, payload in events if kind == "tool_finished" and payload["name"] == "query_abox"]
    assert all(payload["service_events"] == [] for payload in query_events)


def test_final_turn_preflight_extends_single_model_query(service) -> None:
    """Simple final-turn preflights also reserve one execution opportunity."""
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            assert any(
                message["role"] == "user" and "Execute the exact preflighted" in message["content"]
                for message in body["messages"]
            )
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        return httpx.Response(200, json=_content_response("Invoice 1."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=1,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Show one invoice.") == "Invoice 1."
    assert agent.last_outcome == "answer_after_turn_budget"
    assert len(requests) == 3
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "execute"]


def test_final_turn_extension_rejects_extra_or_changed_calls(service) -> None:
    """The extension dispatches only one exact execution from a tool-call batch."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """
    changed_sql = sql.replace("LIMIT 10", "LIMIT 5")
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) == 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
            }]))
        if len(requests) == 5:
            return httpx.Response(200, json=_tool_call_response([
                {"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}},
                {"name": "query_abox", "arguments": {"sql": changed_sql, "parameters": {}}},
                {
                    "name": "query_abox",
                    "arguments": {"sql": sql, "parameters": {"minimum": 10}},
                },
                {
                    "name": "query_abox",
                    "arguments": {
                        "sql": sql,
                        "parameters": {},
                        "expected_schema_ver": "different-snapshot",
                    },
                },
                {"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}},
            ]))
        assert not body.get("tools")
        return httpx.Response(200, json=_content_response("United States has the highest sales."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=4,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "United States has the highest sales."
    )
    assert agent.last_outcome == "answer_after_turn_budget"
    rejected = [
        payload
        for kind, payload in events
        if kind == "tool_finished"
        and payload["result"].get("error", {}).get("code") == "repair_guard"
    ]
    assert len(rejected) == 4
    assert all(payload["service_events"] == [] for payload in rejected)
    dispatched = [
        payload
        for kind, payload in events
        if kind == "tool_finished"
        and payload["name"] == "query_abox"
        and payload["service_events"]
    ]
    assert len(dispatched) == 1
    assert dispatched[0]["name"] == "query_abox"


def test_final_preflight_extension_preserves_two_truncation_recovery_turns(
    service, monkeypatch
) -> None:
    """An extension execution does not consume either truncation recovery turn."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 100
    """
    recovery_sql = "SELECT COUNT(invoice.invoice_id) AS invoice_count FROM Invoice AS invoice"
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }
    _force_response_budget_truncation(service, monkeypatch, sql)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths",
                "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe",
                "arguments": {
                    "recipe": "multi_model_aggregate",
                    "root_model": "Customer",
                    "link_path": ["invoices"],
                    "evidence_plan": evidence_plan,
                },
            }]))
        if len(requests) == 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": sql, "parameters": {}, "mode": "validate"},
            }]))
        if len(requests) == 5:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }]))
        if len(requests) in {6, 7}:
            assert body.get("tools")
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": recovery_sql, "parameters": {}},
            }]))
        assert not body.get("tools")
        return httpx.Response(200, json=_content_response("The complete count is available."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=4,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "The complete count is available."
    )
    assert agent.last_outcome == "answer_after_turn_budget"
    started = [payload for kind, payload in events if kind == "tool_started"]
    query_modes = [
        payload["arguments"].get("mode", "execute")
        for payload in started
        if payload["name"] == "query_abox"
    ]
    assert query_modes[-4:] == ["validate", "execute", "validate", "execute"]
    assert len(requests) == 8


def test_final_preflight_extension_precedes_existing_truncation_recovery(
    service, monkeypatch
) -> None:
    """A prior truncation cannot block the final preflighted evidence query."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    exploratory_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i ORDER BY i.invoice_id LIMIT 100"
    analytical_sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """
    evidence_plan = {
        "root_grain": "Customer",
        "final_projection_aliases": ["country", "sales"],
        "filters": [],
        "result_shape": "bounded_rows",
    }
    _force_response_budget_truncation(service, monkeypatch, exploratory_sql)

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) <= 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": exploratory_sql, "parameters": {}},
            }]))
        if len(requests) == 3:
            return httpx.Response(200, json={"choices": [{"message": {
                "content": None,
                "tool_calls": [
                    {
                        "id": "path",
                        "type": "function",
                        "function": {
                            "name": "find_entity_paths",
                            "arguments": json.dumps({
                                "concept_a": "Customer", "concept_b": "Invoice",
                            }),
                        },
                    },
                    {
                        "id": "recipe",
                        "type": "function",
                        "function": {
                            "name": "get_modeled_sql_recipe",
                            "arguments": json.dumps({
                                "recipe": "multi_model_aggregate",
                                "root_model": "Customer",
                                "link_path": ["invoices"],
                                "evidence_plan": evidence_plan,
                            }),
                        },
                    },
                ],
            }}]})
        if len(requests) == 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"sql": analytical_sql, "parameters": {}, "mode": "validate"},
            }]))
        if len(requests) == 5:
            assert any(
                message["role"] == "user" and "Execute the exact preflighted" in message["content"]
                for message in body["messages"]
            )
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": analytical_sql, "parameters": {}},
            }]))
        assert not body.get("tools")
        return httpx.Response(200, json=_content_response("The complete ranking is available."))

    agent = DemoAgent(
        service,
        _chat_client(handler),
        max_turns=4,
        trace=lambda kind, payload: events.append((kind, payload)),
    )

    assert agent.run("Which customer countries have the highest sales?") == (
        "The complete ranking is available."
    )
    assert agent.last_outcome == "answer_after_turn_budget"
    query_modes = [
        payload["arguments"].get("mode", "execute")
        for kind, payload in events
        if kind == "tool_started" and payload["name"] == "query_abox"
    ]
    assert query_modes == ["validate", "execute", "validate", "execute"]


def test_changed_query_parameters_require_a_new_static_preflight(service) -> None:
    """A preflight is not permission to execute a different parameterized query."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i WHERE i.total >= :minimum LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {"minimum": 5}}}]
                ),
            )
        if len(requests) == 2:
            first_preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert first_preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {"minimum": 10}}}]
                ),
            )
        second_preflight = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert second_preflight["data"]["mode"] == "validate"
        return httpx.Response(200, json=_content_response("The changed query was validated."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("compare invoices")

    assert answer == "The changed query was validated."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "validate"]
    assert all(not payload["service_events"] for kind, payload in events if kind == "tool_finished")


def test_changed_raw_sql_requires_a_new_static_preflight(service) -> None:
    """Formatting changes still require preflight of the exact authored SQL."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    first_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    second_sql = "SELECT  i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": first_sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": second_sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("The revised SQL was validated."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("show one invoice")

    assert answer == "The revised SQL was validated."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "validate"]
    assert all(not payload["service_events"] for kind, payload in events if kind == "tool_finished")


def test_changed_expected_schema_version_requires_a_new_static_preflight(service) -> None:
    """A preflight is pinned to one T-Box snapshot expectation."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    schema_ver = service.recall("Invoice")["schema_ver"]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": sql,
                                "parameters": {},
                                "expected_schema_ver": schema_ver,
                            },
                        }
                    ]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("The new snapshot expectation was validated."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("show one invoice")

    assert answer == "The new snapshot expectation was validated."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [payload["arguments"]["mode"] for payload in started] == ["validate", "validate"]
    assert all(not payload["service_events"] for kind, payload in events if kind == "tool_finished")


def test_preflight_preserves_advanced_multi_model_analysis(service) -> None:
    """Preflight preserves CTEs, derived joins, aggregates, windows, and Links."""
    events: list[tuple[str, dict]] = []
    requests: list[dict] = []
    sql = """
        WITH album_counts AS (
          SELECT artist.artist_id AS artist_id,
                 COUNT(*) AS album_count
          FROM Artist AS artist
          JOIN Album AS album ON artist.albums = album
          GROUP BY artist.artist_id
        ), ranked_album_counts AS (
          SELECT album_counts.artist_id AS artist_id,
                 album_counts.album_count AS album_count,
                 RANK() OVER (ORDER BY album_counts.album_count DESC) AS album_rank
          FROM album_counts AS album_counts
        ), artist_names AS (
          SELECT artist.artist_id AS artist_id,
                 artist.name AS artist_name
          FROM Artist AS artist
        )
        SELECT ranked.artist_id AS artist_id,
               named.artist_name AS artist_name,
               ranked.album_count AS album_count,
               ranked.album_rank AS album_rank
        FROM ranked_album_counts AS ranked
        JOIN artist_names AS named ON ranked.artist_id = named.artist_id
        ORDER BY ranked.album_rank
        LIMIT 1
    """

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{
                        "name": "find_entity_paths",
                        "arguments": {"concept_a": "Artist", "concept_b": "Album"},
                    }]
                ),
            )
        if len(requests) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{
                        "name": "get_modeled_sql_recipe",
                        "arguments": {
                        "recipe": "ranked_aggregate",
                        "root_model": "Artist",
                        "link_path": ["albums"],
                        "evidence_plan": {
                            "root_grain": "Artist",
                            "final_projection_aliases": [
                                "artist_id", "artist_name", "album_count", "album_rank",
                            ],
                            "filters": [],
                            "result_shape": "bounded_rows",
                        },
                        },
                    }]
                ),
            )
        if len(requests) == 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        if len(requests) == 4:
            preflight = json.loads(
                [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
            )
            assert preflight["data"]["mode"] == "validate"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"sql": sql, "parameters": {}}}]
                ),
            )
        execution = json.loads(
            [message for message in body["messages"] if message["role"] == "tool"][-1]["content"]
        )
        assert execution["data"]["items"]
        return httpx.Response(200, json=_content_response("Top artists are available."))

    answer = DemoAgent(
        service,
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).run("which artists release the most albums?")

    assert answer == "Top artists are available."
    started = [payload for kind, payload in events if kind == "tool_started"]
    assert [(payload["name"], payload["arguments"].get("mode")) for payload in started] == [
        ("find_entity_paths", None),
        ("get_modeled_sql_recipe", None),
        ("query_abox", "validate"),
        ("query_abox", "execute"),
    ]


def test_max_turns_stops_runaway_loop(service) -> None:
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("forced stop"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}]),
        )

    agent = DemoAgent(service, _chat_client(handler), max_turns=3)
    assert agent.run("loop") == "forced stop"
    # 3 tool turns + 1 wind-down = exactly 4 requests, never more
    assert len(requests) == 4


def test_repair_circuit_blocks_a_third_equivalent_query_until_ontology_is_rechecked() -> None:
    """Repeated Link repairs must not keep spending query attempts on one route."""
    from oda.errors import OdaError

    class Service:
        def __init__(self) -> None:
            self.query_calls = 0
            self.expand_calls = 0

        @contextmanager
        def trace_listener(self, listener):
            yield

        def query(self, *args, **kwargs):
            self.query_calls += 1
            raise OdaError(
                "validation_error",
                "Modeled SQL requires each JOIN ON predicate to equal one canonical Link template.",
                details={"repair_class": "canonical_link_required"},
            )

        def expand(self, concept, kind=None):
            self.expand_calls += 1
            return {"concept": {"name": concept, "kind": kind}}

    service = Service()
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if not body.get("tools"):
            return httpx.Response(200, json=_content_response("Evidence is unavailable."))
        call = len(requests)
        if call <= 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ],
                    call_id=f"query_{call}",
                ),
            )
        if call == 4:
            guarded = [message for message in body["messages"] if message["role"] == "tool"][-1]
            guarded_result = json.loads(guarded["content"])
            assert guarded_result["error"]["code"] == "repair_guard"
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}],
                    call_id="ontology_recheck",
                ),
            )
        return httpx.Response(200, json=_content_response("Evidence is unavailable."))

    agent = DemoAgent(service, _chat_client(handler), max_turns=5)  # type: ignore[arg-type]

    assert agent.run("follow the invoice link") == "Evidence is unavailable."
    assert service.query_calls == 2
    assert service.expand_calls == 1
    second_failure = json.loads(
        [message for message in requests[2]["messages"] if message["role"] == "tool"][-1]["content"]
    )
    assert second_failure["error"]["repair"]["circuit"] == "open"


def test_repair_circuit_blocks_only_the_same_normalized_modeled_sql_route() -> None:
    """A failed route must not prevent an independent query from running."""
    from oda.agent.tool_runner import _RepairController

    controller = _RepairController()
    failure = {
        "ok": False,
        "error": {
            "code": "validation_error",
            "details": {"repair_class": "canonical_link_required"},
        },
    }
    route = {
        "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
        "parameters": {},
    }

    controller.observe("query_abox", route, failure)
    controller.observe("query_abox", route, failure)

    equivalent = controller.guard(
        "query_abox",
        {"sql": "  SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1  ", "parameters": {}},
    )
    assert equivalent is not None
    assert equivalent["error"]["code"] == "repair_guard"

    independent = controller.guard(
        "query_abox",
        {"sql": "SELECT c.customer_id AS customer_id FROM Customer AS c LIMIT 1", "parameters": {}},
    )
    assert independent is None


@pytest.mark.parametrize(
    ("repair_class", "expected_next_step"),
    [
        ("fanout_aggregate_requires_preaggregation", "Pre-aggregate"),
        ("semantic_from_required", "FROM"),
        ("physical_execution_failed", "portable"),
        ("public_property_required", "declared public Properties"),
        ("wildcard_projection_unsupported", "List each needed public Property"),
        ("parameter_binding_required", "parameters object"),
        ("semantic_type_alignment_required", "portable CAST"),
        ("grouping_expression_required", "GROUP BY"),
        ("portable_expression_required", "CONCAT"),
    ],
)
def test_repair_controller_guides_newly_classified_query_failures(
    repair_class, expected_next_step
) -> None:
    """A repair class must lead to an action, not merely an opaque error code."""
    from oda.agent.tool_runner import _RepairController

    outcome = {
        "ok": False,
        "error": {"code": "validation_error", "details": {"repair_class": repair_class}},
    }

    _RepairController().observe(
        "query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        outcome,
    )

    assert expected_next_step in outcome["error"]["repair"]["next_step"]


def test_chat_api_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        _chat_client(handler).complete([{"role": "user", "content": "hi"}], TOOL_SPECS)
    assert exc.value.code == "internal_error"


def test_chat_result_exposes_provider_reported_usage() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                **_content_response("done"),
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 5,
                    "total_tokens": 17,
                    "prompt_tokens_details": {"cached_tokens": 3},
                    "completion_tokens_details": {"reasoning_tokens": 2},
                },
            },
        )

    result = _chat_client(handler).complete([{"role": "user", "content": "hi"}], TOOL_SPECS)

    assert result.usage is not None
    assert result.usage.to_dict() == {
        "prompt_tokens": 12,
        "completion_tokens": 5,
        "total_tokens": 17,
        "cached_prompt_tokens": 3,
        "reasoning_tokens": 2,
    }


def test_chat_timeout_maps_to_oda_error(monkeypatch) -> None:
    from oda.errors import OdaError

    chat = ChatClient("https://example.com/v1", "k", "m")

    def boom(*args, **kwargs):
        raise httpx.ReadTimeout("read timed out")

    monkeypatch.setattr(chat._client, "post", boom)
    with pytest.raises(OdaError) as exc:
        chat.complete([{"role": "user", "content": "hi"}], TOOL_SPECS)
    assert exc.value.code == "timeout"


def test_agent_survives_chat_timeout(service) -> None:
    from oda.errors import OdaError

    class SlowChat:
        def complete(self, messages, tools):
            raise OdaError("timeout", "chat API timed out")

    answer = DemoAgent(service, SlowChat()).run("hi")
    assert "chat" in answer.lower()  # a friendly message, not a crash


def test_conversation_carries_history_between_turns(service) -> None:

    request_bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        request_bodies.append(body)
        if len(request_bodies) == 1:
            return httpx.Response(
                200, json=_content_response("The concept is Invoice.")
            )
        # the follow-up must see the prior user question and the answer
        roles = [m["role"] for m in body["messages"]]
        contents = [m.get("content") or "" for m in body["messages"]]
        assert "what is a bill?" in contents
        assert "The concept is Invoice." in contents
        assert roles.count("user") == 2
        return httpx.Response(200, json=_content_response("Its customer is Luís."))

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("what is a bill?") == "The concept is Invoice."
    assert conversation.ask("who is its customer?") == "Its customer is Luís."


def test_verbose_trace_reports_llm_and_tool_steps(service) -> None:

    calls: list[dict] = []
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        if len(calls) == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        return httpx.Response(200, json=_content_response("one invoice"))

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("how many invoices?") == "one invoice"

    kinds = [k for k, _ in events]
    assert "llm_tool_calls" in kinds
    llm = dict(events)["llm_tool_calls"]
    assert llm["calls"][0]["name"] == "query_abox"
    finished = [payload for kind, payload in events if kind == "tool_finished"]
    assert finished[0]["call_id"] == "call_1"
    assert finished[0]["service_events"] == []
    query_event = next(
        event["payload"] for event in finished[1]["service_events"] if event["kind"] == "query_abox"
    )
    assert "SELECT" in query_event["sql"]


def test_public_query_trace_uses_an_allowlisted_event_dto() -> None:
    """Agent and Web traces must never serialize trusted physical mappings."""
    from oda.agent.tool_runner import _run_traced_tool

    physical_token = "physical_secret_table__do_not_publish"

    class Service:
        def __init__(self) -> None:
            self._listener = None

        @contextmanager
        def trace_listener(self, listener):
            self._listener = listener
            try:
                yield
            finally:
                self._listener = None

        def query(self, sql, parameters, *, digest=True, include_refs=False, mode="execute", expected_schema_ver=None):
            assert self._listener is not None
            self._listener(
                "query_abox",
                {
                    "modeled_sql": sql,
                    "physical_sql": f"SELECT * FROM {physical_token}",
                    "rows": 1,
                    "truncated": False,
                    "items": [{"nested": {"source": physical_token}}],
                    "secret": {"connection": physical_token},
                },
            )
            return {"items": [{"invoice_id": 1}], "truncated": False}

    sse_events: list[dict] = []
    _run_traced_tool(
        Service(),
        "call-public-event",
        "query_abox",
        {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        lambda kind, payload: sse_events.append(
            {"type": "trace", "kind": kind, "payload": payload}
        ),
    )

    finished = next(event for event in sse_events if event["kind"] == "tool_finished")
    query_event = finished["payload"]["service_events"]
    assert query_event == [
        {
            "kind": "query_abox",
            "payload": {
                "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                "rows": 1,
                "truncated": False,
            },
        }
    ]
    assert physical_token not in json.dumps(finished)


def test_unexpected_tool_error_is_sanitized_for_agent_and_trace() -> None:
    """Unexpected service exceptions never cross the agent's public boundary."""

    secret_dsn = "postgresql://secret-user:secret-password@db/oda"
    physical_sql = "SELECT * FROM physical_customer__do_not_publish"
    leaked_text = f"adapter failed: {secret_dsn}; {physical_sql}"
    requests: list[dict] = []
    events: list[tuple[str, dict]] = []

    class Service:
        @contextmanager
        def trace_listener(self, _listener):
            yield

        def query(self, *_args, **_kwargs):
            raise RuntimeError(leaked_text)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        return httpx.Response(200, json=_content_response("safe recovery"))

    answer = Conversation(
        Service(),  # type: ignore[arg-type]
        _chat_client(handler),
        trace=lambda kind, payload: events.append((kind, payload)),
    ).ask("run a query")

    assert answer == "safe recovery"
    finished = next(payload for kind, payload in events if kind == "tool_finished")
    assert finished["result"] == {
        "ok": False,
        "error": {"code": "internal_error", "message": "internal error"},
    }
    tool_message = next(message for message in requests[1]["messages"] if message["role"] == "tool")
    assert json.loads(tool_message["content"]) == finished["result"]
    public_values = json.dumps({"tool": finished, "client": tool_message})
    assert secret_dsn not in public_values
    assert physical_sql not in public_values


def test_trace_pairs_tool_lifecycle_before_the_next_llm_request(service) -> None:
    """Tool lifecycle events belong to the current agent turn and are ordered."""

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}],
                    call_id="call-expand",
                ),
            )
        return httpx.Response(200, json=_content_response("an invoice"))

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("what is an invoice?") == "an invoice"

    kinds = [kind for kind, _ in events]
    started = kinds.index("tool_started")
    finished = kinds.index("tool_finished")
    assert kinds.index("llm_tool_calls") < started < finished < kinds.index("chat_request", 1)
    assert events[started][1]["call_id"] == "call-expand"
    assert events[finished][1]["call_id"] == "call-expand"
    assert events[finished][1]["result"]["ok"] is True


def test_trace_marks_failed_tool_as_recovered_when_turn_answers(service) -> None:

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        return httpx.Response(200, json=_content_response("Recovered with a different approach."))

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("bad then recover") == "Recovered with a different approach."

    failed = next(payload for kind, payload in events if kind == "tool_finished")
    assert failed["result"]["ok"] is False
    assert failed["failure_status"] == "pending"

    status = next(payload for kind, payload in events if kind == "trace_status")
    assert status["outcome"] == "answer"
    assert status["tools"] == [
        {
            "call_id": failed["call_id"],
            "name": "query_abox",
            "status": "recovered",
            "error_code": "validation_error",
        }
    ]


def test_trace_marks_failed_tool_as_fatal_when_turn_errors(service) -> None:

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        return httpx.Response(500, json={"error": "chat backend down"})

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("bad then chat error").startswith("[chat error]")

    failed = next(payload for kind, payload in events if kind == "tool_finished")
    status = next(payload for kind, payload in events if kind == "trace_status")
    assert status["outcome"] == "chat_error"
    assert status["tools"][0]["call_id"] == failed["call_id"]
    assert status["tools"][0]["status"] == "fatal"


def test_wind_down_forces_answer_when_turns_exhausted(service) -> None:
    from oda.agent import DemoAgent

    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("final answer from gathered data"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}]),
        )

    chat = ChatClient("https://example.com/v1", "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    answer = DemoAgent(service, chat, max_turns=2).run("question")
    assert answer == "final answer from gathered data"
    # the wind-down request must not offer tools
    assert "tools" not in requests[-1]


def test_max_turns_parameter_controls_budget(service) -> None:
    from oda.agent import DemoAgent

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls["n"] += 1
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("wound down"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}]),
        )

    chat = ChatClient("https://example.com/v1", "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    DemoAgent(service, chat, max_turns=3).run("x")
    # 3 tool-call turns + 1 wind-down request
    assert calls["n"] == 4


def test_query_tool_schema_mentions_modeled_sql_constraints() -> None:
    spec = next(t for t in TOOL_SPECS if t["function"]["name"] == "query_abox")
    description = spec["function"]["description"]
    assert "Modeled SQL" in description
    assert "explicit projection aliases" in description
    assert "parameters" in description


def test_demo_action_dispatch_forwards_canonical_preview() -> None:
    from oda.agent.tool_runner import _run_tool
    from contextlib import nullcontext

    captured: dict = {}

    class Service:
        def admit_tool(self, tool, *, mode):
            assert (tool, mode) == ("invoke_action", "preview")
            return nullcontext()

        def invoke_public_action(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"status": "prepared"}

    result = _run_tool(
        Service(),
        "invoke_action",
        {
            "mode": "preview",
            "concept": "Track",
            "action": "set_unit_price",
            "key": 1,
            "args": {"unit_price": 1.29},
            "idempotency_key": "request-1",
        },
    )

    assert result == {"ok": True, "data": {"status": "prepared"}}
    assert captured["args"] == ()
    assert captured["kwargs"] == {"mode": "preview", "concept": "Track", "action": "set_unit_price",
                                  "key": 1, "args": {"unit_price": 1.29}, "idempotency_key": "request-1"}



def test_conversation_reports_outcome_and_attempts(service) -> None:

    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("wound down"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "get_ontology_entity", "arguments": {"concept": "Invoice"}}]),
        )

    conversation = Conversation(service, _chat_client(handler), max_turns=2)
    answer = conversation.ask("question")
    assert answer == "wound down"
    assert conversation.last_outcome == "wound_down"
    assert any(a["tool"] == "get_ontology_entity" for a in conversation.last_attempts)


def test_turn_budget_with_query_evidence_is_reported_separately(service) -> None:
    """A forced final answer with successful data evidence is not a query failure."""
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if not json.loads(request.content).get("tools"):
            return httpx.Response(200, json=_content_response("answer from rows"))
        return httpx.Response(200, json=_tool_call_response([{
            "name": "query_abox",
            "arguments": {"sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1", "parameters": {}},
        }]))

    agent = DemoAgent(service, _chat_client(handler), max_turns=2)
    assert agent.run("question") == "answer from rows"
    assert agent.last_outcome == "answer_after_turn_budget"


def test_conversation_does_not_self_check_answer(service) -> None:
    """Demo answers should not carry post-hoc numeric self-check state."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT i.total AS total FROM Invoice AS i LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ]
                ),
            )
        return httpx.Response(
            200, json=_content_response("The invoice total was $1.98.")
        )

    conversation = Conversation(service, _chat_client(handler))
    answer = conversation.ask("what is the invoice total?")
    assert "1.98" in answer
    assert not hasattr(conversation, "last_checks")
    assert "checks" not in conversation.last_grounding


def test_demo_agent_does_not_expose_self_check_state(service) -> None:

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=_content_response("I can answer that directly.")
        )

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("hi") == "I can answer that directly."
    assert not hasattr(conversation, "last_checks")


def test_conversation_clarifies_and_continues(service) -> None:
    """Ambiguous intent -> [clarify] turn -> user answer -> task continues."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_content_response(
                    "[clarify] Do you mean the Invoice or the Customer?"
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT i.total AS total FROM Invoice AS i LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ]
                ),
            )
        return httpx.Response(
            200, json=_content_response("Invoice 1 totals $1.98.")
        )

    conversation = Conversation(service, _chat_client(handler))
    question = conversation.ask("what is the total?")
    assert conversation.last_outcome == "clarify"
    assert "Invoice" in question and "Customer" in question
    assert not question.startswith("[clarify]")  # prefix stripped for the user

    answer = conversation.ask("I meant Invoice")
    assert conversation.last_outcome == "answer"
    assert "1.98" in answer


def test_clarify_capped_at_two(service) -> None:
    """After two clarification rounds the [clarify] output is a plain answer."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200, json=_content_response(f"[clarify] question {calls}?")
        )

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("q1") and conversation.last_outcome == "clarify"
    assert conversation.ask("a1") and conversation.last_outcome == "clarify"
    third = conversation.ask("a2")
    assert conversation.last_outcome == "answer"
    assert third == "question 3?"  # treated as the final answer


def test_one_shot_detects_clarification(service) -> None:
    from oda.agent import DemoAgent

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=_content_response("[clarify] Which album do you mean?")
        )

    agent = DemoAgent(service, _chat_client(handler))
    answer = agent.run("tell me about that album")
    assert agent.last_outcome == "clarify"
    assert answer == "Which album do you mean?"


def test_conversation_builds_grounding(service) -> None:
    """The user-facing grounding summary collects concepts/query/refs."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "find_ontology_entities", "arguments": {"query": "album"}}]
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT a.title AS title FROM Album AS a LIMIT 2",
                                "parameters": {},
                                "include_refs": True,
                            },
                        }
                    ]
                ),
            )
        if calls == 3:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT a.title AS title FROM Album AS a LIMIT 2",
                                "parameters": {},
                                "include_refs": True,
                            },
                        }
                    ]
                ),
            )
        return httpx.Response(200, json=_content_response("There are 2 albums."))

    conversation = Conversation(service, _chat_client(handler))
    conversation.ask("how many albums?")
    g = conversation.last_grounding
    assert "Album" in g["concepts"]
    assert g["rows"] == 2
    assert g["refs"] == 2
    assert g["truncated"] is True  # limit 2 of 347 rows


def test_parallel_tool_calls_execute_concurrently(service, monkeypatch) -> None:
    """Two independent tool calls in one turn run in parallel, not serially.

    The patched query waits until BOTH calls have entered before returning;
    a serial executor would deadlock the first call and this test would
    time out instead of passing.
    """
    import threading


    lock = threading.Lock()
    entered = 0
    release = threading.Event()
    real_query = service.query

    def slow_query(*args, **kwargs):
        nonlocal entered
        with lock:
            entered += 1
            if entered == 2:
                release.set()
        if not release.wait(timeout=10):
            raise RuntimeError("not parallel: the second call never arrived")
        return real_query(*args, **kwargs)

    monkeypatch.setattr(service, "query", slow_query)

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT a.title AS title FROM Album AS a LIMIT 1",
                                "parameters": {},
                            },
                        },
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT a.name AS name FROM Artist AS a LIMIT 1",
                                "parameters": {},
                            },
                        },
                    ]
                ),
            )
        return httpx.Response(200, json=_content_response("done"))

    result: dict = {}

    def run() -> None:
        conversation = Conversation(service, _chat_client(handler))
        result["answer"] = conversation.ask("two queries?")

    thread = threading.Thread(target=run)
    thread.start()
    assert release.wait(timeout=10), "tool calls did not run in parallel"
    thread.join(timeout=15)
    assert result.get("answer") == "done"


def test_parallel_tool_results_in_call_order(service) -> None:
    """Results are attached to their own ids, in the original call order."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_a",
                                        "type": "function",
                                        "function": {
                                            "name": "find_ontology_entities",
                                            "arguments": json.dumps({"query": "album"}),
                                        },
                                    },
                                    {
                                        "id": "call_b",
                                        "type": "function",
                                        "function": {
                                            "name": "query_abox",
                                            "arguments": json.dumps({
                                                "sql": "SELECT a.title AS title FROM Album AS a LIMIT 1",
                                                "parameters": {},
                                            }),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {
                        "sql": "SELECT a.title AS title FROM Album AS a LIMIT 1",
                        "parameters": {},
                    }}]
                ),
            )
        return httpx.Response(200, json=_content_response("ok"))

    conversation = Conversation(service, _chat_client(handler))
    conversation.ask("albums?")
    tool_msgs = [m for m in conversation._messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call_a", "call_b", "call_1"]
    assert "exact_matches" in tool_msgs[0]["content"]  # recall result first
    assert '"mode": "validate"' in tool_msgs[1]["content"]  # preflight result second
    assert '"items"' in tool_msgs[2]["content"]  # query result after preflight


def test_prompt_has_retry_rule() -> None:
    """The failure self-healing rule is part of the agent prompt."""
    from oda.agent import SYSTEM_PROMPT

    assert "retry ONCE with corrected" in SYSTEM_PROMPT
    assert "Never call the same failing" in SYSTEM_PROMPT


def test_agent_retries_after_tool_failure(service) -> None:
    """A failing tool call is followed by a corrected retry, then success."""

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT n.value AS value FROM Nope AS n LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ]
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_abox",
                            "arguments": {
                                "sql": "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1",
                                "parameters": {},
                            },
                        }
                    ]
                ),
            )
        return httpx.Response(200, json=_content_response("ok, one invoice."))

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("how many invoices?") == "ok, one invoice."
    # the first attempt failed semantic validation, the second succeeded
    assert conversation.last_attempts[0]["ok"] is False
    assert conversation.last_attempts[0]["error_code"] == "validation_error"
    assert conversation.last_attempts[1]["ok"] is True


def test_reference_agent_executes_preflight_id_and_selects_final_evidence(service, monkeypatch) -> None:
    events: list[tuple[str, dict]] = []
    requests: list[tuple[object, dict]] = []
    real_query = service.query

    def observe_query(sql, parameters=None, **kwargs):
        requests.append((sql, kwargs))
        return real_query(sql, parameters, **kwargs)

    monkeypatch.setattr(service, "query", observe_query)
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="preflight"))
        if calls == 2:
            body = json.loads(request.content)
            preflight = json.loads([message for message in body["messages"] if message["role"] == "tool"][-1]["content"])
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"preflight_id": preflight["data"]["preflight_id"]},
            }], call_id="evidence"))
        if calls == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="marker"))
        return httpx.Response(200, json=_content_response("Invoice 1."))

    agent = StrictDemoAgent(service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("Show one invoice") == "Invoice 1."
    assert requests[0][0] == sql and requests[0][1]["mode"] == "validate"
    assert requests[1][0] is None and isinstance(requests[1][1]["preflight_id"], str)
    assert any(kind == "tool_started" and payload["call_id"] == "evidence" and payload["arguments"]["sql"] == sql for kind, payload in events)
    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


def test_reference_agent_marks_missing_final_evidence_when_selection_is_invalid(service) -> None:
    events: list[tuple[str, dict]] = []
    calls = 0
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="preflight"))
        if calls == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="evidence"))
        if calls in {3, 4}:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "unknown"},
            }]))
        return httpx.Response(200, json=_content_response("No final evidence was obtained."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=2,
                            trace=lambda kind, payload: events.append((kind, payload)))
    answer = agent.run("Show one invoice")
    assert agent.last_outcome == "incomplete_evidence"
    assert "could not be completed" in answer
    assert not any(kind == "final_evidence_query" for kind, _ in events)
    assert any(kind == "final_evidence_missing" for kind, _ in events)
    assert calls == 4


def test_invalid_final_evidence_id_exposes_eligible_execution_call_ids(berka_catalog) -> None:
    from contextlib import nullcontext

    class Service:
        semantic_catalog = berka_catalog

        def trace_listener(self, callback):
            return nullcontext()

        def query(self, query, parameters=None, **kwargs):
            if kwargs.get("mode") == "validate":
                return {"preflight_id": "validated-query"}
            return {"items": [{"account_id": 1}], "truncated": False}

    sql = "SELECT account.account_id AS account_id FROM Account AS account LIMIT 1"
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="preflight"))
        if calls == 2:
            body = json.loads(request.content)
            preflight = json.loads([
                message for message in body["messages"] if message["role"] == "tool"
            ][-1]["content"])
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox",
                "arguments": {"preflight_id": preflight["data"]["preflight_id"]},
            }], call_id="evidence"))
        if calls == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "wrong-id"},
            }], call_id="wrong-marker"))
        if calls == 4:
            body = json.loads(request.content)
            failed_marker = json.loads([
                message for message in body["messages"] if message["role"] == "tool"
            ][-1]["content"])
            assert "Valid execution tool call IDs: evidence" in failed_marker["error"]["message"]
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="correct-marker"))
        return httpx.Response(200, json=_content_response("Account 1."))

    agent = StrictDemoAgent(Service(), _chat_client(handler), max_turns=6)
    assert agent.run("Show one account") == "Account 1."


@pytest.mark.parametrize(("question", "expected_call_id"), [
    ("For accounts in 1993, list the account ID and district name.", "rows-result"),
    ("列出账户编号和地区名称。", "rows-result"),
    ("How many accounts are there?", "count-result"),
    ("How many accounts are on the list?", "count-result"),
    ("List out the no. of accounts.", "count-result"),
    ("List the total number of accounts.", "count-result"),
    ("请列出账户总数。", "count-result"),
])
def test_explicit_row_list_requires_non_scalar_final_evidence(
    question: str, expected_call_id: str
) -> None:
    from contextlib import nullcontext

    count_sql = "SELECT COUNT(*) AS account_count FROM Account AS account"
    rows_sql = (
        "SELECT account.account_id AS account_id, district.name AS district_name "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district LIMIT 10"
    )
    events: list[tuple[str, dict]] = []

    class Service:
        def trace_listener(self, callback):
            return nullcontext()

        def query(self, query, parameters=None, **kwargs):
            if kwargs.get("mode") == "validate":
                return {"preflight_id": "count-plan" if query == count_sql else "rows-plan"}
            if kwargs.get("preflight_id") == "count-plan":
                return {"items": [{"account_count": 21}], "truncated": False}
            return {"items": [{"account_id": 1, "district_name": "Prague"}], "truncated": False}

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if not json.loads(request.content).get("tools"):
            return httpx.Response(200, json=_content_response("Account 1."))
        if calls <= 4:
            sql = count_sql if calls <= 2 else rows_sql
            call_id = ("count-plan-call", "count-result", "rows-plan-call", "rows-result")[calls - 1]
            arguments = {"sql": sql, "parameters": {}} if calls % 2 else {
                "preflight_id": "count-plan" if calls == 2 else "rows-plan"
            }
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": arguments,
            }], call_id=call_id))
        if calls <= 6:
            call_id = "count-result" if calls == 5 else "rows-result"
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": call_id},
            }], call_id=f"marker-{calls}"))
        return httpx.Response(200, json=_content_response("Account 1."))

    agent = StrictDemoAgent(
        Service(), _chat_client(handler), max_turns=5,
        trace=lambda kind, payload: events.append((kind, payload)),
    )
    agent.run(question)

    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [
        {"call_id": expected_call_id}
    ]


def test_grouped_counts_remain_row_evidence() -> None:
    from oda.agent.tool_runner import _scalar_aggregate_query

    sql = (
        "SELECT district.region AS region, COUNT(account.account_id) AS account_count "
        "FROM District AS district JOIN Account AS account "
        "ON district.accounts = account GROUP BY district.region"
    )

    assert not _scalar_aggregate_query(sql)


@pytest.mark.parametrize(("question", "expected_markers"), [
    (
        "For accounts in 1993, list the account ID, district name and region.",
        [{"call_id": "rows-result"}],
    ),
    ("List the top nine districts by number of account holders.", []),
])
def test_bird_119_row_lookup_finishes_after_rejected_count(
    berka_catalog, question: str, expected_markers: list[dict]
) -> None:
    from contextlib import nullcontext

    count_sql = (
        "SELECT COUNT(*) AS matching_accounts FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district"
    )
    rows_sql = (
        "SELECT account.account_id AS account_id, district.name AS district_name, "
        "district.region AS district_region FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district "
        "ORDER BY district.region, district.name, account.account_id LIMIT 100"
    )
    hops = [{"from": "Account", "link": "servicing_district", "to": "District"}]
    events: list[tuple[str, dict]] = []

    class Service:
        semantic_catalog = berka_catalog

        def trace_listener(self, callback):
            return nullcontext()

        def relate(self, concept_a, concept_b, kind_a=None, kind_b=None):
            return {"paths": [{"hops": hops}]}

        def modeled_sql_recipe(self, recipe, root_model, link_path=None):
            return {"recipe": recipe, "root_model": root_model, "path_context": {"hops": hops}}

        def query(self, query, parameters=None, **kwargs):
            if kwargs.get("mode") == "validate":
                return {"preflight_id": "rows-plan"}
            return {
                "items": [{"account_id": 1, "district_name": "Prague", "district_region": "Prague"}],
                "truncated": False,
            }

    calls = [
        ("count", "query_abox", {"sql": count_sql, "parameters": {}}),
        ("path", "find_entity_paths", {"concept_a": "Account", "concept_b": "District"}),
        ("recipe", "get_modeled_sql_recipe", {
            "recipe": "row_lookup", "root_model": "Account", "link_path": ["servicing_district"],
        }),
        ("rows-plan-call", "query_abox", {"sql": rows_sql, "parameters": {}}),
        ("rows-result", "query_abox", {"preflight_id": "rows-plan"}),
        ("marker", "submit_final_evidence", {"call_id": "rows-result"}),
    ]
    index = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal index
        body = json.loads(request.content)
        if index == 1 and expected_markers:
            recovery_messages = [
                message["content"] for message in body["messages"]
                if message["role"] == "user" and "recovery" in message["content"].lower()
            ]
            assert any(
                "row_lookup" in message and "COUNT(*)" in message
                for message in recovery_messages
            )
        if not body.get("tools"):
            return httpx.Response(200, json=_content_response("Account 1, Prague."))
        call_id, name, arguments = calls[index]
        index += 1
        return httpx.Response(200, json=_tool_call_response([{
            "name": name, "arguments": arguments,
        }], call_id=call_id))

    agent = StrictDemoAgent(
        Service(), _chat_client(handler), max_turns=5,
        trace=lambda kind, payload: events.append((kind, payload)),
    )
    agent.run(question)

    assert [payload for kind, payload in events if kind == "final_evidence_query"] == expected_markers


@pytest.mark.parametrize("submit_marker", [True, False])
def test_chinook_completed_row_query_can_be_selected_after_rejected_exploration(
    chinook_catalog, submit_marker: bool,
) -> None:
    from contextlib import nullcontext

    rows_sql = (
        "SELECT customer.customer_id AS customer_id FROM Customer AS customer "
        "WHERE NOT EXISTS (SELECT 1 FROM Invoice AS invoice "
        "WHERE customer.invoices = invoice) LIMIT 100"
    )
    exploratory_sql = (
        "SELECT COUNT(*) AS customer_count FROM Customer AS customer "
        "JOIN Invoice AS invoice ON customer.invoices = invoice"
    )
    events: list[tuple[str, dict]] = []

    class Service:
        semantic_catalog = chinook_catalog

        def trace_listener(self, callback):
            return nullcontext()

        def query(self, query, parameters=None, **kwargs):
            if kwargs.get("mode") == "validate":
                return {"preflight_id": "no-purchase-query"}
            return {"items": [], "truncated": False}

    calls = [
        ("preflight", "query_abox", {"sql": rows_sql, "mode": "validate"}),
        ("evidence", "query_abox", {"preflight_id": "no-purchase-query"}),
        ("exploration", "query_abox", {"sql": exploratory_sql}),
    ]
    if submit_marker:
        calls.append(("marker", "submit_final_evidence", {"call_id": "evidence"}))
    index = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal index
        if index == 3:
            body = json.loads(request.content)
            assert any(
                message["role"] == "user"
                and "prior complete query" in message["content"]
                and "evidence" in message["content"]
                for message in body["messages"]
            )
        if index == len(calls):
            return httpx.Response(200, json=_content_response("No customers lack purchases."))
        call_id, name, arguments = calls[index]
        index += 1
        return httpx.Response(200, json=_tool_call_response([{
            "name": name, "arguments": arguments,
        }], call_id=call_id))

    agent = StrictDemoAgent(
        Service(), _chat_client(handler), max_turns=5,
        trace=lambda kind, payload: events.append((kind, payload)),
    )
    answer = agent.run("Which customers have never purchased any tracks?")
    if submit_marker:
        assert answer == "No customers lack purchases."
        assert [payload for kind, payload in events if kind == "final_evidence_query"] == [
            {"call_id": "evidence"}
        ]
    else:
        assert agent.last_outcome == "incomplete_evidence"
        assert not any(kind == "final_evidence_query" for kind, _ in events)


def test_chinook_employee_customer_count_accepts_discovered_inverse_link(
    chinook_catalog,
) -> None:
    from oda.agent.tool_runner import _AnalyticalPlanController

    sql = (
        "SELECT employee.employee_id AS employee_id, "
        "employee.full_name AS employee_name, "
        "COUNT(customer.customer_id) AS customer_count "
        "FROM Employee AS employee LEFT JOIN Customer AS customer "
        "ON customer.support_rep = employee "
        "GROUP BY employee.employee_id, employee.full_name "
        "ORDER BY customer_count DESC LIMIT 100"
    )
    hops = [{"from": "Employee", "link": "customers", "to": "Customer"}]
    controller = _AnalyticalPlanController(chinook_catalog)
    controller.observe("find_entity_paths", {}, {
        "ok": True, "data": {"paths": [{"hops": hops}]},
    })
    controller.observe("get_modeled_sql_recipe", {
        "recipe": "multi_model_aggregate", "root_model": "Employee", "link_path": ["customers"],
        "evidence_plan": {
            "root_grain": "Employee",
            "final_projection_aliases": ["employee_id", "employee_name", "customer_count"],
            "filters": [], "result_shape": "bounded_rows",
        },
    }, {"ok": True, "data": {"path_context": {"hops": hops}}})

    assert controller.guard("query_abox", {"sql": sql, "mode": "validate"}) is None
    wrong_root_sql = sql.replace(
        "FROM Employee AS employee LEFT JOIN Customer AS customer "
        "ON customer.support_rep = employee",
        "FROM Customer AS customer JOIN Employee AS employee "
        "ON customer.support_rep = employee",
    )
    assert controller.guard("query_abox", {"sql": wrong_root_sql, "mode": "validate"}) is not None
    assert controller.guard(
        "query_abox", {"sql": sql.replace("AS employee_name", "AS name"), "mode": "validate"}
    ) is not None


@pytest.mark.parametrize(("row_list_requested", "rejected_sql", "successful_sql"), [
    (
        False,
        "SELECT COUNT(*) AS n FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district",
        "SELECT account.account_id AS account_id, district.name AS district_name "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district",
    ),
    (
        True,
        "SELECT COUNT(*) AS n FROM Account AS account "
        "JOIN District AS district ON account.servicing_district = district",
        "SELECT client.client_id AS client_id, district.name AS district_name "
        "FROM Client AS client JOIN District AS district "
        "ON client.home_district = district",
    ),
    (
        True,
        "SELECT district.region AS region, COUNT(account.account_id) AS account_count "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district "
        "GROUP BY district.region ORDER BY account_count DESC LIMIT 10",
        "SELECT account.account_id AS account_id, district.name AS district_name "
        "FROM Account AS account JOIN District AS district "
        "ON account.servicing_district = district",
    ),
])
def test_row_lookup_recovery_keeps_unrelated_analytical_plan(
    berka_catalog, row_list_requested: bool, rejected_sql: str, successful_sql: str
) -> None:
    from oda.agent.tool_runner import _RepairController

    controller = _RepairController(
        berka_catalog, row_list_requested=row_list_requested
    )
    controller.open_analytical_plan_recovery({"sql": rejected_sql})
    hops = [{"from": "Account", "link": "servicing_district", "to": "District"}]
    controller.observe("find_entity_paths", {}, {"ok": True, "data": {"paths": [{"hops": hops}]}})
    controller.observe("get_modeled_sql_recipe", {
        "recipe": "row_lookup", "root_model": "Account", "link_path": ["servicing_district"],
    }, {"ok": True, "data": {"path_context": {"hops": hops}}})
    controller.observe("query_abox", {"sql": successful_sql, "mode": "execute"}, {
        "ok": True, "data": {"items": [{"id": 1}], "truncated": False},
    })

    assert controller.analytical_plan_recovery_task() is not None


def test_final_evidence_marker_recovers_when_model_submits_preflight_id(service) -> None:
    """A completed query can still be marked after the model confuses two IDs."""
    sql = "SELECT COUNT(i.invoice_id) AS invoice_count FROM Invoice AS i"
    events: list[tuple[str, dict]] = []
    calls = 0
    preflight_id = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls, preflight_id
        calls += 1
        body = json.loads(request.content)
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="validation"))
        if calls == 2:
            validated = json.loads([m for m in body["messages"] if m["role"] == "tool"][-1]["content"])
            preflight_id = validated["data"]["preflight_id"]
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"preflight_id": preflight_id},
            }], call_id="evidence"))
        if calls == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": preflight_id},
            }], call_id="wrong_marker"))
        if calls == 4:
            assert body.get("tools")
            assert any(m["role"] == "user" and "evidence" in m["content"] for m in body["messages"])
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="correct_marker"))
        return httpx.Response(200, json=_content_response("There is one invoice."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=2,
                            trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("How many invoices are there?") == "There is one invoice."
    assert agent.last_outcome == "answer_after_turn_budget"
    assert [p for kind, p in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


@pytest.mark.parametrize("failure_code", ["db_error", "preflight_authorization_rejected"])
def test_reference_agent_retries_execution_or_repreflights_after_rejection(
    service, monkeypatch, failure_code: str
) -> None:
    events: list[tuple[str, dict]] = []
    requests: list[tuple[object, dict]] = []
    real_query = service.query
    failed = False

    def flaky_query(sql, parameters=None, **kwargs):
        nonlocal failed
        requests.append((sql, kwargs))
        if kwargs.get("preflight_id") and not failed:
            failed = True
            raise OdaError(failure_code, "synthetic execution failure")
        return real_query(sql, parameters, **kwargs)

    monkeypatch.setattr(service, "query", flaky_query)
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    calls = 0
    first_preflight_id: str | None = None

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls, first_preflight_id
        calls += 1
        if calls == 2:
            body = json.loads(request.content)
            preflight = json.loads([message for message in body["messages"] if message["role"] == "tool"][-1]["content"])
            first_preflight_id = preflight["data"]["preflight_id"]
        if calls in {1, 2, 3} or (failure_code == "preflight_authorization_rejected" and calls == 4):
            call_id = "evidence" if calls == (4 if failure_code == "preflight_authorization_rejected" else 3) else f"query_{calls}"
            arguments = (
                {"preflight_id": first_preflight_id}
                if calls == 3 and failure_code == "preflight_authorization_rejected"
                else {"sql": sql, "parameters": {}}
            )
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": arguments,
            }], call_id=call_id))
        if calls == (5 if failure_code == "preflight_authorization_rejected" else 4):
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="marker"))
        return httpx.Response(200, json=_content_response("Invoice 1."))

    agent = StrictDemoAgent(service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("Show one invoice") == "Invoice 1."
    assert agent.last_outcome == "answer"
    modes = [kwargs.get("mode", "execute") for _, kwargs in requests]
    assert modes == (["validate", "execute", "validate", "execute"] if failure_code == "preflight_authorization_rejected" else ["validate", "execute", "execute"])
    assert all(sql is None for sql, kwargs in requests if kwargs.get("preflight_id"))
    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


@pytest.mark.parametrize("failure_code", ["db_error", "preflight_authorization_rejected"])
def test_final_turn_preflight_survives_execution_failure_and_selects_evidence(
    service, monkeypatch, failure_code: str
) -> None:
    sql = """
        SELECT customer.country AS country, SUM(invoice.total) AS sales
        FROM Customer AS customer
        JOIN Invoice AS invoice ON customer.invoices = invoice
        GROUP BY customer.country
        ORDER BY sales DESC
        LIMIT 10
    """
    events: list[tuple[str, dict]] = []
    real_query = service.query
    failed = False

    def flaky_query(query, parameters=None, **kwargs):
        nonlocal failed
        if kwargs.get("preflight_id") and not failed:
            failed = True
            raise OdaError(failure_code, "synthetic execution failure")
        return real_query(query, parameters, **kwargs)

    monkeypatch.setattr(service, "query", flaky_query)
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths", "arguments": {"concept_a": "Customer", "concept_b": "Invoice"},
            }]))
        if calls == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe", "arguments": {
                    "recipe": "multi_model_aggregate", "root_model": "Customer",
                    "link_path": ["invoices"], "evidence_plan": {
                        "root_grain": "Customer", "final_projection_aliases": ["country", "sales"],
                        "filters": [], "result_shape": "bounded_rows",
                    },
                },
            }]))
        last_query_turn = 6 if failure_code == "preflight_authorization_rejected" else 5
        if calls <= last_query_turn:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="evidence" if calls == last_query_turn else f"query_{calls}"))
        if calls == last_query_turn + 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="marker"))
        return httpx.Response(200, json=_content_response("United States leads."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=3,
                            trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("Which customer country has the highest sales?") == "United States leads."
    assert agent.last_outcome == "answer_after_turn_budget"
    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


def test_single_model_final_turn_requires_executed_evidence_marker(service) -> None:
    sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    events: list[tuple[str, dict]] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="evidence" if calls == 2 else "preflight"))
        if calls == 3:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="marker"))
        return httpx.Response(200, json=_content_response("Invoice 1."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=1,
                            trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("Show one invoice") == "Invoice 1."
    assert agent.last_outcome == "answer_after_turn_budget"
    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


@pytest.mark.parametrize("sql", [
    """SELECT i.invoice_id AS invoice_id, i.total AS total
       FROM Invoice AS i JOIN Customer AS c ON i.customer = c
       WHERE i.invoice_date >= CAST('2010-01-01' AS TIMESTAMP) AND c.country = 'USA'
       ORDER BY i.total ASC LIMIT 1""",
    """SELECT i.invoice_id AS invoice_id, c.city AS city, c.country AS country
       FROM Invoice AS i JOIN Customer AS c ON i.customer = c
       WHERE i.invoice_date >= CAST('2010-01-01' AS TIMESTAMP)
       ORDER BY i.invoice_id LIMIT 10""",
])
def test_final_turn_completes_bird_98_119_query_shapes(service, sql: str) -> None:
    """Final-turn execution covers ranked filtering and linked projections."""
    events: list[tuple[str, dict]] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "find_entity_paths", "arguments": {"concept_a": "Invoice", "concept_b": "Customer"},
            }]))
        if calls == 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "get_modeled_sql_recipe", "arguments": {
                    "recipe": "multi_model_aggregate", "root_model": "Invoice",
                    "link_path": ["customer"], "evidence_plan": {
                        "root_grain": "Invoice", "final_projection_aliases": (
                            ["invoice_id", "total"] if "i.total AS total" in sql
                            else ["invoice_id", "city", "country"]
                        ),
                        "filters": [], "result_shape": "bounded_rows",
                    },
                },
            }]))
        if calls <= 4:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": sql, "parameters": {}},
            }], call_id="evidence" if calls == 4 else "preflight"))
        if calls == 5:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "submit_final_evidence", "arguments": {"call_id": "evidence"},
            }], call_id="marker"))
        return httpx.Response(200, json=_content_response("Completed."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=3,
                            trace=lambda kind, payload: events.append((kind, payload)))
    assert agent.run("Find invoices") == "Completed."
    assert agent.last_outcome == "answer_after_turn_budget"
    assert [payload for kind, payload in events if kind == "final_evidence_query"] == [{"call_id": "evidence"}]


def test_final_preflight_invalidates_earlier_exploratory_evidence(service) -> None:
    exploratory_sql = "SELECT i.invoice_id AS invoice_id FROM Invoice AS i LIMIT 1"
    final_sql = "SELECT COUNT(i.invoice_id) AS invoice_count FROM Invoice AS i"
    events: list[tuple[str, dict]] = []
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls <= 2:
            return httpx.Response(200, json=_tool_call_response([{
                "name": "query_abox", "arguments": {"sql": exploratory_sql, "parameters": {}},
            }], call_id="exploration" if calls == 2 else f"query_{calls}"))
        if calls == 3:
            return httpx.Response(200, json=_tool_call_response([
                {"name": "query_abox", "arguments": {"sql": final_sql, "parameters": {}}},
                {"name": "submit_final_evidence", "arguments": {"call_id": "exploration"}},
            ], call_id="batch"))
        return httpx.Response(200, json=_content_response("Exploratory answer."))

    agent = StrictDemoAgent(service, _chat_client(handler), max_turns=3,
                            trace=lambda kind, payload: events.append((kind, payload)))
    answer = agent.run("How many invoices are there?")
    assert agent.last_outcome == "incomplete_evidence"
    assert "could not be completed" in answer
    assert not any(kind == "final_evidence_query" for kind, _ in events)
    assert any(
        kind == "tool_finished"
        and payload["name"] == "submit_final_evidence"
        and payload["result"].get("error", {}).get("code") == "validation_error"
        for kind, payload in events
    )
