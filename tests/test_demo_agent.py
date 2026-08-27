"""Tests for the reference demo agent (F1-B): a pull-based tool loop.

The chat endpoint is mocked (httpx MockTransport); no real LLM is used.
"""

from __future__ import annotations

from contextlib import contextmanager
import io
import json

import httpx
import pytest

from oda.agent import ChatClient, DemoAgent, TOOL_SPECS
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox


def _chat_client(handler) -> ChatClient:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ChatClient(
        "https://example.com/v1", "sk-test", "qwen-test", client=client
    )


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)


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


def test_public_tool_specs_registered() -> None:
    names = {t["function"]["name"] for t in TOOL_SPECS}
    assert names == {
        "find_ontology_entities",
        "get_ontology_entity",
        "query_abox",
        "invoke_action",
        "find_entity_paths",
        "inspect_abox",
        "plan_abox_query",
        "find_properties",
        "list_ontology_entities",
        "evaluate_rule",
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


def test_demo_rule_error_preserves_structured_details() -> None:
    from oda.agent.tool_runner import _run_tool
    from oda.errors import OdaError

    class Service:
        @contextmanager
        def admit_tool(self, _tool):
            yield

        def evaluate_rule(self, **kwargs):
            raise OdaError(
                "rule_evaluation_incomplete",
                "step budget exhausted",
                details={
                    "rule": "EligibleCustomer",
                    "rule_step": "eligible",
                    "reason": "step_budget",
                },
            )

    result = _run_tool(
        Service(),  # type: ignore[arg-type]
        "evaluate_rule",
        {"rule": "EligibleCustomer"},
    )

    assert result["error"]["details"] == {
        "rule": "EligibleCustomer",
        "rule_step": "eligible",
        "reason": "step_budget",
    }


def test_prompt_does_not_expose_verify_tool() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "verify" not in {t["function"]["name"] for t in TOOL_SPECS}
    assert "call verify" not in SYSTEM_PROMPT
    assert "verify individual workflow step DSLs" not in SYSTEM_PROMPT


def test_prompt_explains_plan_abox_query_hint_and_having_boundaries() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "plan_abox_query hints support only" in SYSTEM_PROMPT
    assert "Do not pass include_properties to plan_abox_query" in SYSTEM_PROMPT
    assert "hints.path must be a list of concept names" in SYSTEM_PROMPT
    assert "not a string like A -> B" in SYSTEM_PROMPT
    assert "cannot_plan.code=ambiguous_path" in SYSTEM_PROMPT
    assert "do not rely on plan_abox_query to infer business meaning" in SYSTEM_PROMPT
    assert "having keys must be aggregate aliases" in SYSTEM_PROMPT
    assert "raw field filters belong in where" in SYSTEM_PROMPT


def test_prompt_guides_rule_discovery_and_semantic_only_handling() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "Object Types and Rules" in SYSTEM_PROMPT
    assert "call get_ontology_entity on the relevant Rule before evaluating it" in SYSTEM_PROMPT
    assert "semantic-only Rules as business context" in SYSTEM_PROMPT
    assert "never claim semantic-only Rules were deterministically evaluated" in SYSTEM_PROMPT


def test_prompt_requires_multi_question_answers_to_cover_each_subgoal() -> None:
    from oda.agent.prompts import SYSTEM_PROMPT

    assert "Sub-goals" in SYSTEM_PROMPT
    assert "Do not answer only the first sub-goal" in SYSTEM_PROMPT
    assert "cover every sub-goal" in SYSTEM_PROMPT


def test_multi_question_turn_does_not_add_local_subgoal_checklist(service) -> None:
    from oda.agent import Conversation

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


def test_plan_abox_query_validation_error_explains_supported_hint_fields(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "plan_abox_query",
        {
            "intent": "track duration and sales",
            "hints": {
                "concepts": ["Track"],
                "include_properties": ["milliseconds"],
            },
        },
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert "plan_abox_query hints support only" in result["error"]["hint"]
    assert "get_ontology_entity or inspect_abox" in result["error"]["hint"]


def test_plan_abox_query_validation_error_explains_path_must_be_concept_list(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "plan_abox_query",
        {
            "intent": "compare customer country music preference",
            "hints": {
                "concepts": ["Customer"],
                "path": "Customer -> Invoice -> InvoiceLine -> Track -> Genre",
            },
        },
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert "hints.path must be a list of concept names" in result["error"]["hint"]
    assert "Customer\", \"Invoice\", \"InvoiceLine\"" in result["error"]["hint"]
    assert "dotted strings are property paths" in result["error"]["hint"]


def test_plan_abox_query_executes_returned_workflow_and_includes_execution() -> None:
    from contextlib import nullcontext

    from oda.agent.tool_runner import _run_traced_tool

    class Service:
        def __init__(self) -> None:
            self.queries: list[tuple[dict, bool]] = []

        def trace_listener(self, listener):
            return nullcontext()

        def plan_abox_query(self, intent, hints=None):
            return {
                "intent": intent,
                "workflow": {
                    "steps": [
                        {"id": "customers", "dsl": {"select": "Customer"}}
                    ]
                },
            }

        def query(self, query, cursor=None, *, include_refs=False):
            self.queries.append((query, include_refs))
            return {"items": [{"customer_id": "c-1"}], "truncated": False}

    service = Service()
    outcome = _run_traced_tool(
        service,  # type: ignore[arg-type]
        "call-plan",
        "plan_abox_query",
        {"intent": "find customers"},
        None,
    )

    assert outcome["ok"] is True
    assert outcome["data"]["execution"] == {
        "ok": True,
        "data": {
            "steps": [
                {
                    "id": "customers",
                    "dsl": {"select": "Customer"},
                    "items": [{"customer_id": "c-1"}],
                    "truncated": False,
                }
            ]
        },
    }
    assert service.queries == [({"select": "Customer"}, True)]


def test_query_having_validation_error_explains_aggregate_aliases(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "query_abox",
        {
            "query": {
                "select": "Track",
                "group_by": ["milliseconds"],
                "aggregate": [
                    {
                        "function": "sum",
                        "property": "invoice_lines.quantity",
                        "alias": "tracks_with_sales",
                    }
                ],
                "having": {"invoice_lines.quantity": {"$gt": 0}},
            },
        },
    )

    assert result["ok"] is False
    assert result["error"]["code"] == "validation_error"
    assert "having keys must be aggregate aliases" in result["error"]["hint"]
    assert "Use where for raw field filters" in result["error"]["hint"]


def test_query_abox_lifts_misplaced_include_refs_from_query_dsl(service) -> None:
    from oda.agent.tool_runner import _run_tool

    result = _run_tool(
        service,
        "query_abox",
        {
            "query": {
                "select": "Invoice",
                "aggregate": [{"function": "count", "alias": "invoice_count"}],
                "include_refs": True,
            }
        },
    )

    assert result["ok"] is True
    assert list(result["data"]["items"][0]) == ["invoice_count"]
    assert result["data"]["items"][0]["invoice_count"] >= 0


def test_query_abox_accepts_json_string_query_from_agent() -> None:
    from oda.transport.tool_arguments import normalize_query_abox_arguments

    arguments = normalize_query_abox_arguments(
        {
            "query": json.dumps(
                {
                    "select": "Invoice",
                    "aggregate": [{"function": "count", "alias": "invoice_count"}],
                }
            )
        }
    )

    assert arguments["query"] == {
        "select": "Invoice",
        "aggregate": [{"function": "count", "alias": "invoice_count"}],
    }
    assert "include_refs" not in arguments


def test_query_abox_accepts_json_string_wrapped_tool_payload() -> None:
    from oda.transport.tool_arguments import normalize_query_abox_arguments

    arguments = normalize_query_abox_arguments(
        {
            "query": json.dumps(
                {
                    "query": {
                        "select": "Invoice",
                        "aggregate": [
                            {"function": "count", "alias": "invoice_count"}
                        ],
                    },
                    "include_refs": True,
                }
            )
        }
    )

    assert arguments["query"] == {
        "select": "Invoice",
        "aggregate": [{"function": "count", "alias": "invoice_count"}],
    }
    assert arguments["include_refs"] is True


def test_query_abox_top_level_include_refs_wins_over_misplaced_value(service) -> None:
    from oda.transport.tool_arguments import normalize_query_abox_arguments

    arguments = normalize_query_abox_arguments(
        {
            "include_refs": True,
            "query": {
                "select": "Invoice",
                "include_refs": False,
            },
        }
    )

    assert arguments["query"] == {"select": "Invoice"}
    assert arguments["include_refs"] is True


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
    from oda.agent import Conversation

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
            {
                "query": {
                    "select": "Invoice",
                    "group_by": ["customer.country"],
                    "aggregate": [{"function": "sum", "property": "total"}],
                    "having": {"customer.country": "USA"},
                }
            },
            ["having keys must be aggregate aliases", "Use where"],
        ),
        (
            "plan_abox_query",
            {
                "intent": "sales by country",
                "hints": {"concepts": ["Invoice"], "include_properties": ["total"]},
            },
            ["plan_abox_query hints support only", "get_ontology_entity or inspect_abox"],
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
                    [{"name": "query_abox", "arguments": {"query": {"select": "Nope"}}}]
                ),
            )
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert '"unknown_concept"' in tool_msgs[0]["content"]
        return httpx.Response(200, json=_content_response("concept not found"))

    assert DemoAgent(service, _chat_client(handler)).run("find Nope") == "concept not found"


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


def test_chat_api_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    from oda.errors import OdaError

    with pytest.raises(OdaError) as exc:
        _chat_client(handler).complete([{"role": "user", "content": "hi"}], TOOL_SPECS)
    assert exc.value.code == "internal_error"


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
    from oda.agent import Conversation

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
    from oda.agent import Conversation

    calls: list[dict] = []
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"query": {"select": "Invoice", "limit": 1}}}]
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
    finished = next(payload for kind, payload in events if kind == "tool_finished")
    assert finished["call_id"] == "call_1"
    query_event = next(event["payload"] for event in finished["service_events"] if event["kind"] == "query_abox")
    assert "SELECT" in query_event["sql"]


def test_trace_pairs_tool_lifecycle_before_the_next_llm_request(service) -> None:
    """Tool lifecycle events belong to the current agent turn and are ordered."""
    from oda.agent import Conversation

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
    from oda.agent import Conversation

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"query": {"select": "Nope"}}}]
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
            "error_code": "unknown_concept",
        }
    ]


def test_trace_marks_failed_tool_as_fatal_when_turn_errors(service) -> None:
    from oda.agent import Conversation

    calls = 0
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_abox", "arguments": {"query": {"select": "Nope"}}}]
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


def test_query_tool_schema_mentions_date_ranges() -> None:
    spec = next(t for t in TOOL_SPECS if t["function"]["name"] == "query_abox")
    description = spec["function"]["description"]
    assert "$gte" in description
    assert "invoice_date" in description


def test_demo_action_dispatch_forwards_approval_and_dry_run() -> None:
    from oda.agent.tool_runner import _run_tool

    captured: dict = {}

    class Service:
        def invoke_action(self, *args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return {"dry_run": True}

    result = _run_tool(
        Service(),
        "invoke_action",
        {
            "concept": "Track",
            "action": "set_unit_price",
            "key": 1,
            "args": {"unit_price": 1.29},
            "idempotency_key": "request-1",
            "approval_id": 42,
            "dry_run": True,
        },
    )

    assert result == {"ok": True, "data": {"dry_run": True}}
    assert captured["args"] == ("Track", "set_unit_price", 1, {"unit_price": 1.29}, "request-1", 42)
    assert captured["kwargs"] == {"dry_run": True}


def test_demo_rule_dispatch_forwards_the_full_evaluation_request() -> None:
    from oda.agent.tool_runner import _run_tool

    captured: dict = {}

    class Service:
        from contextlib import contextmanager

        @contextmanager
        def admit_tool(self, _tool):
            yield

        def evaluate_rule(self, **kwargs):
            captured.update(kwargs)
            return {"rule": "EligibleCustomer", "matches": []}

    result = _run_tool(
        Service(),
        "evaluate_rule",
        {
            "rule": "EligibleCustomer",
            "inputs": {"as_of": "2026-08-25"},
            "subjects": [{"customer_id": "c-1"}],
            "limit": 5,
            "cursor": "page-2",
            "include_evidence": False,
            "explain": True,
        },
    )

    assert result == {"ok": True, "data": {"rule": "EligibleCustomer", "matches": []}}
    assert captured == {
        "rule": "EligibleCustomer",
        "inputs": {"as_of": "2026-08-25"},
        "subjects": [{"customer_id": "c-1"}],
        "limit": 5,
        "cursor": "page-2",
        "include_evidence": False,
        "explain": True,
    }


def test_trace_summarizes_rule_evaluation_and_incomplete_reason() -> None:
    from oda.agent.trace import TracePrinter

    stream = io.StringIO()
    trace = TracePrinter(stream=stream)
    trace(
        "tool_finished",
        {
            "call_id": "call-rule",
            "name": "evaluate_rule",
            "result": {
                "ok": True,
                "data": {
                    "rule": "EligibleCustomer",
                    "decisions": [{"state": "matched"}, {"state": "not_matched"}],
                    "explanation": {"steps": [{"id": "query"}, {"id": "result"}]},
                },
            },
        },
    )
    trace(
        "tool_finished",
        {
            "call_id": "call-incomplete",
            "name": "evaluate_rule",
            "result": {
                "ok": False,
                "error": {
                    "code": "rule_evaluation_incomplete",
                    "details": {"rule": "EligibleCustomer", "reason": "step_budget"},
                },
            },
        },
    )

    text = stream.getvalue()
    assert "EligibleCustomer: 1 matched, 1 not_matched; 2 steps" in text
    assert "rule_evaluation_incomplete (pending; EligibleCustomer; step_budget)" in text


def test_conversation_reports_outcome_and_attempts(service) -> None:
    from oda.agent import Conversation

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


def test_conversation_does_not_self_check_answer(service) -> None:
    """Demo answers should not carry post-hoc numeric self-check state."""
    from oda.agent import Conversation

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
                                "query": {
                                    "select": "Invoice",
                                    "limit": 1,
                                    "project": ["total"],
                                }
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
    from oda.agent import Conversation

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=_content_response("I can answer that directly.")
        )

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("hi") == "I can answer that directly."
    assert not hasattr(conversation, "last_checks")


def test_conversation_clarifies_and_continues(service) -> None:
    """Ambiguous intent -> [clarify] turn -> user answer -> task continues."""
    from oda.agent import Conversation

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
                                "query": {
                                    "select": "Invoice",
                                    "limit": 1,
                                    "project": ["total"],
                                }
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
    from oda.agent import Conversation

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
    from oda.agent import Conversation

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
                                "query": {
                                    "select": "Album",
                                    "limit": 2,
                                    "project": ["title"],
                                },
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

    from oda.agent import Conversation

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
                                "query": {"select": "Album", "limit": 1, "project": ["title"]}
                            },
                        },
                        {
                            "name": "query_abox",
                            "arguments": {
                                "query": {"select": "Artist", "limit": 1, "project": ["name"]}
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
    from oda.agent import Conversation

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
                                            "arguments": json.dumps(
                                                {"query": {"select": "Album", "limit": 1, "project": ["title"]}}
                                            ),
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        return httpx.Response(200, json=_content_response("ok"))

    conversation = Conversation(service, _chat_client(handler))
    conversation.ask("albums?")
    tool_msgs = [m for m in conversation._messages if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["call_a", "call_b"]
    assert "exact_matches" in tool_msgs[0]["content"]  # recall result first
    assert '"items"' in tool_msgs[1]["content"]  # query result second


def test_prompt_has_retry_rule() -> None:
    """The failure self-healing rule is part of the agent prompt."""
    from oda.agent import SYSTEM_PROMPT

    assert "retry ONCE with corrected" in SYSTEM_PROMPT
    assert "Never call the same failing" in SYSTEM_PROMPT


def test_agent_retries_after_tool_failure(service) -> None:
    """A failing tool call is followed by a corrected retry, then success."""
    from oda.agent import Conversation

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
                            "arguments": {"query": {"select": "Nope", "limit": 1}},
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
                            "arguments": {"query": {"select": "Invoice", "limit": 1}},
                        }
                    ]
                ),
            )
        return httpx.Response(200, json=_content_response("ok, one invoice."))

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("how many invoices?") == "ok, one invoice."
    # the first attempt failed (unknown concept), the second succeeded
    assert conversation.last_attempts[0]["ok"] is False
    assert conversation.last_attempts[0]["error_code"] == "unknown_concept"
    assert conversation.last_attempts[1]["ok"] is True
