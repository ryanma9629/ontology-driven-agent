"""Tests for the reference demo agent (F1-B): a pull-based tool loop.

The chat endpoint is mocked (httpx MockTransport); no real LLM is used.
"""

from __future__ import annotations

import json

import httpx
import pytest

from oda.demo import ChatClient, DemoAgent, TOOL_SPECS
from oda.service import OdaService
from oda.tbox.loader import load_tbox


def _chat_client(handler) -> ChatClient:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ChatClient(
        "https://example.com/v1", "sk-test", "qwen-test", client=client
    )


@pytest.fixture(scope="module")
def service(engine):
    return OdaService(load_tbox("examples/chinook.yaml"), engine)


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


def test_five_tool_specs_registered() -> None:
    names = {t["function"]["name"] for t in TOOL_SPECS}
    assert names == {
        "recall_ontology",
        "expand",
        "query_ontology",
        "invoke_action",
        "ontology_domains",
        "relate",
        "property_values",
        "sample",
        "plan_query",
        "verify",
        "property_lookup",
        "list_concepts",
        "column_stats",
    }


def test_agent_recalls_then_answers(service) -> None:
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200, json=_tool_call_response([{"name": "recall_ontology", "arguments": {"query": "bill"}}])
            )
        # second call must carry the tool result as a tool message
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert tool_msgs and "Invoice" in tool_msgs[0]["content"]
        return httpx.Response(200, json=_content_response("It's the Invoice."))

    agent = DemoAgent(service, _chat_client(handler))
    answer = agent.run("what is a bill?")
    assert answer == "It's the Invoice."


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
                        {"name": "expand", "arguments": {"concept": "Invoice"}},
                        {"name": "ontology_domains", "arguments": {}},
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
                    [{"name": "query_ontology", "arguments": {"query": {"select": "Nope"}}}]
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
            json=_tool_call_response([{"name": "expand", "arguments": {"concept": "Invoice"}}]),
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
    from oda.demo import Conversation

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
    from oda.demo import Conversation

    calls: list[dict] = []
    events: list[tuple[str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "query_ontology", "arguments": {"query": {"select": "Invoice", "limit": 1}}}]
                ),
            )
        return httpx.Response(200, json=_content_response("one invoice"))

    conversation = Conversation(
        service, _chat_client(handler), trace=lambda kind, payload: events.append((kind, payload))
    )
    assert conversation.ask("how many invoices?") == "one invoice"

    kinds = [k for k, _ in events]
    assert "llm_tool_calls" in kinds
    assert "query" in kinds
    llm = dict(events)["llm_tool_calls"]
    assert llm["calls"][0]["name"] == "query_ontology"
    query_event = dict(events)["query"]
    assert "SELECT" in query_event["sql"]


def test_wind_down_forces_answer_when_turns_exhausted(service) -> None:
    from oda.demo import DemoAgent

    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("final answer from gathered data"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "expand", "arguments": {"concept": "Invoice"}}]),
        )

    chat = ChatClient("https://example.com/v1", "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    answer = DemoAgent(service, chat, max_turns=2).run("question")
    assert answer == "final answer from gathered data"
    # the wind-down request must not offer tools
    assert "tools" not in requests[-1]


def test_max_turns_parameter_controls_budget(service) -> None:
    from oda.demo import DemoAgent

    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls["n"] += 1
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("wound down"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "expand", "arguments": {"concept": "Invoice"}}]),
        )

    chat = ChatClient("https://example.com/v1", "k", "m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    DemoAgent(service, chat, max_turns=3).run("x")
    # 3 tool-call turns + 1 wind-down request
    assert calls["n"] == 4


def test_query_tool_schema_mentions_date_ranges() -> None:
    spec = next(t for t in TOOL_SPECS if t["function"]["name"] == "query_ontology")
    description = spec["function"]["description"]
    assert "$gte" in description
    assert "invoice_date" in description


def test_demo_action_dispatch_forwards_approval_and_dry_run() -> None:
    from oda.demo import _run_tool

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


def test_conversation_reports_outcome_and_attempts(service) -> None:
    from oda.demo import Conversation

    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        if "tools" not in body or not body.get("tools"):
            return httpx.Response(200, json=_content_response("wound down"))
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "expand", "arguments": {"concept": "Invoice"}}]),
        )

    conversation = Conversation(service, _chat_client(handler), max_turns=2)
    answer = conversation.ask("question")
    assert answer == "wound down"
    assert conversation.last_outcome == "wound_down"
    assert any(a["tool"] == "expand" for a in conversation.last_attempts)


def test_conversation_self_checks_answer(service) -> None:
    """Answer-level grounding: numeric claims are verified against rows."""
    from oda.demo import Conversation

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
                            "name": "query_ontology",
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
    assert conversation.last_checks
    assert any(c["status"] == "verified" for c in conversation.last_checks)


def test_conversation_no_checks_without_query(service) -> None:
    from oda.demo import Conversation

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=_content_response("I can answer that directly.")
        )

    conversation = Conversation(service, _chat_client(handler))
    assert conversation.ask("hi") == "I can answer that directly."
    assert conversation.last_checks == []


def test_conversation_clarifies_and_continues(service) -> None:
    """Ambiguous intent -> [clarify] turn -> user answer -> task continues."""
    from oda.demo import Conversation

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
                            "name": "query_ontology",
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
    from oda.demo import Conversation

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
    from oda.demo import DemoAgent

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
    from oda.demo import Conversation

    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [{"name": "recall_ontology", "arguments": {"query": "album"}}]
                ),
            )
        if calls == 2:
            return httpx.Response(
                200,
                json=_tool_call_response(
                    [
                        {
                            "name": "query_ontology",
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

    from oda.demo import Conversation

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
                            "name": "query_ontology",
                            "arguments": {
                                "query": {"select": "Album", "limit": 1, "project": ["title"]}
                            },
                        },
                        {
                            "name": "query_ontology",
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
    from oda.demo import Conversation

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
                                            "name": "recall_ontology",
                                            "arguments": json.dumps({"query": "album"}),
                                        },
                                    },
                                    {
                                        "id": "call_b",
                                        "type": "function",
                                        "function": {
                                            "name": "query_ontology",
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
    from oda.demo import SYSTEM_PROMPT

    assert "retry ONCE with corrected" in SYSTEM_PROMPT
    assert "Never call the same failing" in SYSTEM_PROMPT


def test_agent_retries_after_tool_failure(service) -> None:
    """A failing tool call is followed by a corrected retry, then success."""
    from oda.demo import Conversation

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
                            "name": "query_ontology",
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
                            "name": "query_ontology",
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
