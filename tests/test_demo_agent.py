"""Tests for the reference demo agent (F1-B): a pull-based tool loop.

The chat endpoint is mocked (httpx MockTransport); no real LLM is used.
"""

from __future__ import annotations

import json

import httpx
import pytest

from ontoda.demo import ChatClient, DemoAgent, TOOL_SPECS
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox


def _chat_client(handler) -> ChatClient:
    client = httpx.Client(transport=httpx.MockTransport(handler))
    return ChatClient(
        "https://example.com/v1", "sk-test", "qwen-test", client=client
    )


@pytest.fixture(scope="module")
def service(engine):
    return OntodaService(load_tbox("examples/chinook.yaml"), engine)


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
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_tool_call_response([{"name": "expand", "arguments": {"concept": "Invoice"}}]),
        )

    agent = DemoAgent(service, _chat_client(handler), max_turns=3)
    answer = agent.run("loop")
    assert "max turns" in answer


def test_chat_api_error_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "bad key"}})

    from ontoda.errors import OntodaError

    with pytest.raises(OntodaError) as exc:
        _chat_client(handler).complete([{"role": "user", "content": "hi"}], TOOL_SPECS)
    assert exc.value.code == "internal_error"
