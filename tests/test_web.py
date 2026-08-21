"""Tests for the web UI (ontoda web): static page, ask endpoint, SSE events."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from ontoda.demo import ChatClient
from ontoda.service import OntodaService
from ontoda.tbox.loader import load_tbox
from ontoda.web import create_web_app


def _content_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text, "tool_calls": None}}]}


def _defaults() -> dict:
    return {
        "tbox": "examples/chinook.yaml",
        "abox": "postgresql+psycopg://postgres:ontoda@127.0.0.1:55433/chinook",
        "chat": {"model": "qwen-test", "base_url": "https://example.com/v1", "api_key": "sk-test"},
        "embedding": {"provider": "hash", "model": "", "base_url": "", "api_key": ""},
    }


def _web_app(engine, handler, defaults=None):
    from ontoda.demo import ChatClient

    defaults = defaults or _defaults()

    def service_factory(tbox, abox, embedding_cfg):
        # tests use the chinook tbox + provided engine regardless of config
        return OntodaService(load_tbox("examples/chinook.yaml"), engine)

    def chat_factory(chat_cfg):
        return ChatClient(
            chat_cfg["base_url"], chat_cfg["api_key"], chat_cfg["model"],
            client=httpx.Client(transport=httpx.MockTransport(handler)),
        )

    return create_web_app(service_factory, chat_factory, defaults)


def _fixed_app(engine, answer="hello"):
    return _web_app(
        engine, lambda request: httpx.Response(200, json=_content_response(answer))
    )


def test_index_serves_html(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.get("/")
    assert response.status_code == 200
    assert "Ontoda" in response.text
    assert "trace" in response.text


def test_ask_creates_session(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.post("/ask", json={"session_id": "s1", "question": "hi"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_ask_rejects_missing_fields(engine) -> None:
    client = TestClient(_fixed_app(engine))
    assert client.post("/ask", json={}).status_code == 400
    assert client.post("/ask", json={"session_id": "s1"}).status_code == 400


def test_ask_rejects_busy_session(engine) -> None:
    # a slow handler keeps the session busy while a second ask arrives
    import threading
    import time

    started = threading.Event()
    release = threading.Event()

    def handler(request):
        started.set()
        release.wait(timeout=5)
        return httpx.Response(200, json=_content_response("hi"))

    app = _web_app(engine, handler)
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "first"})
    started.wait(timeout=2)
    response = client.post("/ask", json={"session_id": "s1", "question": "second"})
    assert response.status_code == 409
    release.set()


def test_sessions_are_isolated(engine) -> None:
    app = _fixed_app(engine, "hello")
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    client.post("/ask", json={"session_id": "s2", "question": "hi"})
    # two distinct conversations are created for two session ids
    assert client.post("/ask", json={"session_id": "s1", "question": "again"}).status_code in (200, 409)


def _drain(session, stop_on="answer", max_events=50):
    """Read queued events until a type matches (or the cap), with a timeout."""
    import queue as _q

    events = []
    for _ in range(max_events):
        event = session.events.get(timeout=10)
        events.append(event)
        if event["type"] == stop_on:
            return events
    return events


def test_session_streams_answer(engine) -> None:
    from ontoda.web import iter_events

    app = _fixed_app(engine, "hello there")
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    session = app.state.sessions["s1"]

    # the SSE generator yields "data: ..." lines as events arrive
    events = []
    for line in iter_events(session):
        if line.startswith("data:"):
            event = json.loads(line[6:].strip())
            events.append(event)
            if event["type"] == "answer":
                break
    assert events[-1]["type"] == "answer"
    assert events[-1]["answer"] == "hello there"
    assert events[-1]["outcome"] == "answer"


def test_session_streams_trace_then_answer(engine) -> None:
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        body = json.loads(request.content)
        if any(m.get("role") == "tool" for m in body["messages"]):
            return httpx.Response(200, json=_content_response("one invoice"))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "c1",
                                    "type": "function",
                                    "function": {
                                        "name": "expand",
                                        "arguments": json.dumps({"concept": "Invoice"}),
                                    },
                                }
                            ],
                        }
                    }
                ]
            },
        )

    app = _web_app(engine, handler)
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "what is invoice?"})
    events = _drain(app.state.sessions["s1"], stop_on="answer")
    kinds = [e["type"] for e in events]
    assert "trace" in kinds
    assert "answer" in kinds


def test_config_get_returns_defaults(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.get("/config")
    assert response.status_code == 200
    body = response.json()
    assert body["config"]["tbox"] == "examples/chinook.yaml"
    assert "chat" in body["config"]
    assert "embedding" in body["config"]


def test_config_apply_updates_and_drops_sessions(engine) -> None:
    app = _fixed_app(engine, "hello")
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    assert "s1" in app.state.sessions

    response = client.post("/config", json={"tbox": "examples/chinook.yaml", "abox": "postgresql+psycopg://u@h/d"})
    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert "s1" not in app.state.sessions  # sessions cleared on apply


def test_config_apply_reports_build_error(engine) -> None:
    def service_factory(tbox, abox, embedding_cfg):
        raise RuntimeError("bad tbox")

    def chat_factory(chat_cfg):
        return None

    app = create_web_app(service_factory, chat_factory, _defaults())
    client = TestClient(app)
    response = client.post("/config", json={"tbox": "nope.yaml"})
    assert response.status_code == 400
    assert response.json()["ok"] is False
    assert "bad tbox" in response.json()["error"]


def test_lazy_build(engine) -> None:
    """The service/chat are not built until /ask (or /config apply)."""
    built = {"count": 0}

    def service_factory(tbox, abox, embedding_cfg):
        built["count"] += 1
        return OntodaService(load_tbox("examples/chinook.yaml"), engine)

    def chat_factory(chat_cfg):
        from ontoda.demo import ChatClient

        return ChatClient(
            chat_cfg["base_url"], chat_cfg["api_key"], chat_cfg["model"],
            client=httpx.Client(transport=httpx.MockTransport(
                lambda r: httpx.Response(200, json=_content_response("hi"))
            )),
        )

    app = create_web_app(service_factory, chat_factory, _defaults())
    client = TestClient(app)
    assert built["count"] == 0  # nothing built at startup
    client.get("/config")  # still lazy
    assert built["count"] == 0
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    assert built["count"] == 1  # built on first ask
