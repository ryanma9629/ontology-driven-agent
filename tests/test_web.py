"""Tests for the web UI (oda demo --web): static page, ask endpoint, SSE events."""

from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from oda.agent import ChatClient
from oda.application.service import OdaService
from oda.tbox.loader import load_tbox
from oda.tbox.rules import RuleDef
from oda.transport.web.app import create_web_app


def _content_response(text: str) -> dict:
    return {"choices": [{"message": {"content": text, "tool_calls": None}}]}


def test_load_demo_question_regions_reads_tbox_sibling_yaml(tmp_path) -> None:
    from oda.transport.web.app import load_demo_question_regions

    tbox = tmp_path / "tbox.yaml"
    tbox.write_text("version: 3\ndomains: {}\nobject_types: {}\n", encoding="utf-8")
    (tmp_path / "demo_questions.yaml").write_text(
        "regions:\n"
        "  quick:\n"
        "    questions:\n"
        "      - id: hello\n"
        "        question: Hello?\n",
        encoding="utf-8",
    )

    assert load_demo_question_regions(tbox) == [
        {"name": "quick", "questions": [{"id": "hello", "question": "Hello?"}]}
    ]


def test_load_demo_question_regions_accepts_session_based_demo_questions(tmp_path) -> None:
    """Marketing scenarios organize questions by isolated investigation sessions."""
    from oda.transport.web.app import load_demo_question_regions

    tbox = tmp_path / "tbox.yaml"
    tbox.write_text("version: 3\ndomains: {}\nobject_types: {}\n", encoding="utf-8")
    (tmp_path / "demo_questions.yaml").write_text(
        "sessions:\n"
        "  - id: payroll_investigation\n"
        "    questions:\n"
        "      - id: large_outflows\n"
        "        question: Which payroll customers have large outflows?\n",
        encoding="utf-8",
    )

    assert load_demo_question_regions(tbox) == [
        {
            "name": "payroll_investigation",
            "questions": [
                {"id": "large_outflows", "question": "Which payroll customers have large outflows?"}
            ],
        }
    ]


def _defaults() -> dict:
    return {
        "tbox": "examples/chinook/tbox.yaml",
        "abox": "postgresql+psycopg://postgres:oda@127.0.0.1:55433/chinook",
        "chat": {"model": "qwen-test", "base_url": "https://example.com/v1", "api_key": "sk-test"},
        "embedding": {"model": "", "base_url": "", "api_key": ""},
    }


def _web_app(engine, handler, defaults=None):
    from oda.agent import ChatClient

    defaults = defaults or _defaults()

    def service_factory(tbox, abox, embedding_cfg):
        # tests use the chinook tbox + provided engine regardless of config
        return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)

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


def _app_with_rules(engine):
    """Build a demo app with semantic Rule metadata only."""
    tbox = load_tbox("examples/chinook/tbox.yaml")
    rules = {
        "high_value_invoice": RuleDef.model_validate({
            "code": "INV-100",
            "name": "High-value invoice",
            "purpose": "Identify invoices that merit review.",
            "definition": "An invoice is high-value when its recorded total is at least 100.00.",
            "domains": ["sales"],
            "aliases": ["large invoice"],
        }),
        "review_required_invoice": RuleDef.model_validate({
            "name": "Review-required invoice",
            "purpose": "Describe invoices that require a manual review.",
            "definition": "An invoice may require review when a reviewer identifies an exception.",
            "domains": ["sales"],
        }),
    }
    # Rules are supported by v4.  Do not relabel a v4 canonical-Link T-Box as
    # legacy, because that would ask the catalog to resolve nonexistent legacy
    # LinkSource mappings.
    rule_tbox = tbox.model_copy(update={"rules": rules})
    created_services = []

    def service_factory(tbox_path, abox, embedding_cfg):
        service = OdaService(rule_tbox, engine)

        created_services.append(service)
        return service

    app = create_web_app(service_factory, lambda cfg: None, _defaults())
    return app, created_services


def test_index_serves_html(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.get("/")
    assert response.status_code == 200
    assert "Oda" in response.text
    assert "trace" in response.text


def test_trace_rows_use_native_disclosure_without_a_display_mode_switcher() -> None:
    """Trace history is always available; each row controls its own detail."""
    source = (Path("src/oda/transport/web/static/app.js")).read_text(encoding="utf-8")
    page = (Path("src/oda/transport/web/static/index.html")).read_text(encoding="utf-8")
    styles = (Path("src/oda/transport/web/static/style.css")).read_text(encoding="utf-8")

    assert "let sessionEvents = [];" in source
    assert "function renderTraceHistory()" in source
    assert '.filter((event) => event.type === "trace" && event.kind !== "trace_status")' in source
    assert ".forEach(renderTrace);" in source
    assert 'document.createElement("details")' in source
    assert 'document.createElement("summary")' in source
    assert "level" not in source
    assert 'id="level"' not in page
    assert "--bg: #f" in styles
    assert "sessionEvents = [];" in source  # only new-session/config reset paths


def test_trace_payloads_use_a_progressive_json_tree() -> None:
    source = (Path("src/oda/transport/web/static/app.js")).read_text(encoding="utf-8")
    styles = (Path("src/oda/transport/web/static/style.css")).read_text(encoding="utf-8")

    assert "function renderJsonTree" in source
    assert 'node.className = "json-node"' in source
    assert 'document.createElement("details")' in source
    assert "jsonHighlight" not in source
    assert ".json-tree" in styles
    assert ".json-node" in styles


def test_trace_distinguishes_recovered_and_fatal_tool_failures() -> None:
    source = (Path("src/oda/transport/web/static/app.js")).read_text(encoding="utf-8")
    styles = (Path("src/oda/transport/web/static/style.css")).read_text(encoding="utf-8")

    assert "traceStatusByCallId" in source
    assert "trace_status" in source
    assert "failed → recovered" in source
    assert "failed · fatal" in source
    assert ".trace-recovered" in styles
    assert ".trace-fatal" in styles


def test_web_deterministic_grounding_label_is_english() -> None:
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")

    assert 'g.textContent = "Evidence · "' in source
    assert "依据" not in source


def test_ontology_modal_static_shell_exists() -> None:
    page = Path("src/oda/transport/web/static/index.html").read_text(encoding="utf-8")
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")
    styles = Path("src/oda/transport/web/static/style.css").read_text(encoding="utf-8")

    assert 'id="toggle-ontology"' in page
    assert 'id="side-pane"' in page
    assert 'id="ontology-modal"' in page
    assert 'id="ontology-panel"' in page
    assert 'id="close-ontology"' in page
    assert 'class="side-tab' not in page
    assert 'data-side-tab="ontology"' not in page
    assert 'data-ontology-tab="overview"' in page
    assert 'data-ontology-tab="tbox"' in page
    assert 'data-ontology-tab="abox"' in page
    assert 'fetch("/ontology")' in source
    assert "function renderOntology" in source
    assert "function renderTBoxBrowser" in source
    assert "function renderABoxBrowser" in source
    assert "function openOntologyModal" in source
    assert "function closeOntologyModal" in source
    assert '["role", table.source_role]' not in source
    assert "setSideTab" not in source
    assert ".ontology-card" in styles
    assert ".ontology-tabs" in styles
    assert ".ontology-modal-body" in styles


def test_demo_question_picker_static_shell_exists() -> None:
    page = Path("src/oda/transport/web/static/index.html").read_text(encoding="utf-8")
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")
    styles = Path("src/oda/transport/web/static/style.css").read_text(encoding="utf-8")

    assert 'id="demo-question-picker"' in page
    assert 'id="demo-question-region"' in page
    assert 'id="demo-question"' in page
    assert 'id="send"' in page
    assert 'id="ask-demo-question"' not in page
    assert 'fetch("/demo-questions")' in source
    assert "function loadDemoQuestions" in source
    assert "function submitQuestion" in source
    assert "const question = questionEl.value.trim() || selectedDemoQuestion();" in source
    assert ".demo-question-picker" in styles


def test_web_demo_exposes_a_server_backed_scenario_picker() -> None:
    """The browser must be able to choose a declared scenario without exposing its DSN."""
    page = Path("src/oda/transport/web/static/index.html").read_text(encoding="utf-8")
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")

    assert 'id="scenario-picker"' in page
    assert 'fetch("/scenarios")' in source
    assert 'fetch(`/scenarios/${encodeURIComponent(scenarioId)}/select`' in source


def test_web_settings_only_expose_model_configuration() -> None:
    page = Path("src/oda/transport/web/static/index.html").read_text(encoding="utf-8")
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")
    styles = Path("src/oda/transport/web/static/style.css").read_text(encoding="utf-8")

    assert 'id="cfg-tbox"' not in page
    assert 'id="cfg-abox"' not in page
    assert 'id="cfg-chat-model"' in page
    assert 'id="cfg-emb-model"' in page
    assert "tbox: $(\"#cfg-tbox\")" not in source
    assert "abox: $(\"#cfg-abox\")" not in source
    assert "height: 36px" in styles


def test_llm_tool_calls_trace_has_no_leading_icon() -> None:
    source = (Path("src/oda/transport/web/static/app.js")).read_text(encoding="utf-8")

    assert 'llm_tool_calls:   { color: "var(--primary)" }' in source
    assert "style.icon ? `<span class=\"trace-icon\">${style.icon}</span>` : \"\"" in source


def test_ask_creates_session(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.post("/ask", json={"session_id": "s1", "question": "hi"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_ask_rejects_missing_fields(engine) -> None:
    client = TestClient(_fixed_app(engine))
    assert client.post("/ask", json={}).status_code == 400
    assert client.post("/ask", json={"session_id": "s1"}).status_code == 400


def test_demo_questions_endpoint_reads_grouped_questions_next_to_tbox(engine) -> None:
    client = TestClient(_fixed_app(engine))

    body = client.get("/demo-questions").json()

    assert [region["name"] for region in body["regions"]] == [
        "objective", "analysis", "boundary",
    ]
    objective = body["regions"][0]["questions"]
    assert len(objective) == 30
    assert objective[0] == {
        "id": "sales_top_countries",
        "question": "Which country has the highest total sales, and what are the top five countries by sales?",
    }


def test_demo_questions_endpoint_is_empty_when_tbox_has_no_sibling_questions_file(engine, tmp_path) -> None:
    defaults = {**_defaults(), "tbox": str(tmp_path / "tbox.yaml")}
    client = TestClient(_web_app(engine, lambda request: httpx.Response(
        200, json=_content_response("hello")
    ), defaults))

    assert client.get("/demo-questions").json() == {"regions": []}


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
    from oda.transport.web.app import iter_events

    app = _fixed_app(engine, "hello there")
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    session = app.state.sessions["s1"]

    # the cancellable SSE generator yields "data: ..." lines as events arrive
    async def consume() -> list[dict]:
        events = []
        async for line in iter_events(session, poll_interval=0):
            if line.startswith("data:"):
                event = json.loads(line[6:].strip())
                events.append(event)
                if event["type"] == "answer":
                    break
        return events

    events = asyncio.run(consume())
    assert events[-1]["type"] == "answer"
    assert events[-1]["answer"] == "hello there"
    assert events[-1]["outcome"] == "answer"
    assert "checks" not in events[-1]


def test_sse_generator_stops_when_client_disconnects() -> None:
    from oda.transport.web.app import _Session, iter_events

    class _DisconnectedRequest:
        async def is_disconnected(self) -> bool:
            return True

    async def consume() -> list[str]:
        session = _Session(conversation=None)
        return [
            line async for line in iter_events(
                session, request=_DisconnectedRequest(), poll_interval=0
            )
        ]

    assert asyncio.run(consume()) == ['data: {"type": "connected"}\n\n']


def test_sse_generator_stops_when_the_server_begins_shutdown() -> None:
    from oda.transport.web.app import _Session, iter_events

    async def consume() -> list[str]:
        session = _Session(conversation=None)
        shutdown_requested = threading.Event()
        shutdown_requested.set()
        return [
            line async for line in iter_events(
                session,
                shutdown_requested=shutdown_requested,
                poll_interval=0,
            )
        ]

    assert asyncio.run(consume()) == ['data: {"type": "connected"}\n\n']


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
                                        "name": "get_ontology_entity",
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


def test_tool_trace_stays_with_the_session_that_started_it(engine) -> None:
    """Creating another session must not redirect an in-flight tool result."""
    import threading

    tool_started = threading.Event()
    release_tool = threading.Event()
    made_services: list[OdaService] = []

    def service_factory(tbox, abox, embedding_cfg):
        service = OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)
        original_expand = service.expand

        def slow_expand(concept, kind=None):
            tool_started.set()
            release_tool.wait(timeout=5)
            return original_expand(concept)

        service.expand = slow_expand
        made_services.append(service)
        return service

    def handler(request):
        body = json.loads(request.content)
        if any(message.get("role") == "tool" for message in body["messages"]):
            return httpx.Response(200, json=_content_response("invoice"))
        if body["messages"][-1].get("content") == "second":
            return httpx.Response(200, json=_content_response("second answer"))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": None, "tool_calls": [{
                    "id": "s1-expand", "type": "function",
                    "function": {"name": "get_ontology_entity", "arguments": json.dumps({"concept": "Invoice"})},
                }]}}]
            },
        )

    defaults = _defaults()
    app = create_web_app(service_factory, lambda cfg: ChatClient(
        cfg["base_url"], cfg["api_key"], cfg["model"],
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    ), defaults)
    client = TestClient(app)
    assert client.post("/ask", json={"session_id": "s1", "question": "first"}).status_code == 200
    assert tool_started.wait(timeout=2)
    assert client.post("/ask", json={"session_id": "s2", "question": "second"}).status_code == 200
    release_tool.set()

    s1_events = _drain(app.state.sessions["s1"], stop_on="answer")
    s2_events = _drain(app.state.sessions["s2"], stop_on="answer")
    s1_trace = [event for event in s1_events if event["type"] == "trace"]
    s2_trace = [event for event in s2_events if event["type"] == "trace"]
    assert any(event["kind"] == "tool_started" for event in s1_trace)
    assert any(event["kind"] == "tool_finished" for event in s1_trace)
    assert not any(
        event["kind"] == "tool_finished"
        and event["payload"]["call_id"] == "s1-expand"
        for event in s2_trace
    )


def test_config_get_returns_defaults(engine) -> None:
    client = TestClient(_fixed_app(engine))
    response = client.get("/config")
    assert response.status_code == 200
    body = response.json()
    assert body["config"]["tbox"] == "examples/chinook/tbox.yaml"
    assert "chat" in body["config"]
    assert "embedding" in body["config"]


def test_scenarios_endpoint_discovers_declared_example_configs(monkeypatch, tmp_path) -> None:
    """Only complete scenario declarations become safe browser-visible choices."""
    monkeypatch.chdir(tmp_path)
    examples = tmp_path / "examples"
    (examples / "alpha").mkdir(parents=True)
    (examples / "alpha" / "scenario.yaml").write_text(
        "name: Alpha demo\ntbox: tbox.yaml\nabox: postgresql://alpha\n",
        encoding="utf-8",
    )
    (examples / "beta").mkdir()
    (examples / "beta" / "scenario.yaml").write_text(
        "name: Beta demo\ntbox: ontology.yaml\nabox: postgresql://beta\n",
        encoding="utf-8",
    )
    (examples / "incomplete").mkdir()
    (examples / "incomplete" / "scenario.yaml").write_text(
        "name: Incomplete\ntbox: tbox.yaml\n",
        encoding="utf-8",
    )
    defaults = {
        **_defaults(),
        "tbox": "examples/beta/ontology.yaml",
        "abox": "postgresql://beta",
    }
    app = create_web_app(lambda *_: None, lambda _: None, defaults)

    response = TestClient(app).get("/scenarios")

    assert response.status_code == 200
    assert response.json() == {
        "scenarios": [
            {"id": "alpha", "name": "Alpha demo", "selected": False},
            {"id": "beta", "name": "Beta demo", "selected": True},
        ]
    }


def test_selecting_scenario_rebuilds_the_demo_and_drops_sessions(monkeypatch, tmp_path) -> None:
    """Selecting a declared scenario applies its server-side T-Box/A-Box binding."""
    monkeypatch.chdir(tmp_path)
    examples = tmp_path / "examples"
    (examples / "alpha").mkdir(parents=True)
    (examples / "alpha" / "scenario.yaml").write_text(
        "name: Alpha demo\ntbox: tbox.yaml\nabox: postgresql://alpha\n",
        encoding="utf-8",
    )
    built: list[tuple[str, str]] = []

    def service_factory(tbox, abox, embedding_cfg):
        built.append((tbox, abox))
        return object()

    app = create_web_app(service_factory, lambda _: object(), _defaults())
    app.state.sessions["old-session"] = object()

    response = TestClient(app).post("/scenarios/alpha/select")

    assert response.status_code == 200
    assert response.json() == {
        "ok": True,
        "scenario": {"id": "alpha", "name": "Alpha demo", "selected": True},
    }
    assert built == [("examples/alpha/tbox.yaml", "postgresql://alpha")]
    assert app.state.sessions == {}


def test_selecting_scenario_reloads_that_scenarios_demo_questions(monkeypatch, tmp_path) -> None:
    """The Questions picker follows the T-Box selected by the scenario picker."""
    monkeypatch.chdir(tmp_path)
    examples = tmp_path / "examples"
    for name, questions in {
        "alpha": "regions:\n  overview:\n    questions:\n      - Alpha question?\n",
        "beta": (
            "sessions:\n  - id: investigation\n    questions:\n"
            "      - id: beta_question\n        question: Beta question?\n"
        ),
    }.items():
        directory = examples / name
        directory.mkdir(parents=True)
        (directory / "scenario.yaml").write_text(
            f"name: {name.title()} demo\ntbox: tbox.yaml\nabox: postgresql://{name}\n",
            encoding="utf-8",
        )
        (directory / "demo_questions.yaml").write_text(questions, encoding="utf-8")

    defaults = {**_defaults(), "tbox": "examples/alpha/tbox.yaml", "abox": "postgresql://alpha"}
    app = create_web_app(lambda *_: object(), lambda _: object(), defaults)
    client = TestClient(app)

    assert client.get("/demo-questions").json() == {
        "regions": [{"name": "overview", "questions": [{"id": "q1", "question": "Alpha question?"}]}]
    }
    assert client.post("/scenarios/beta/select").status_code == 200
    assert client.get("/demo-questions").json() == {
        "regions": [{"name": "investigation", "questions": [{"id": "beta_question", "question": "Beta question?"}]}]
    }


def test_ontology_endpoint_returns_tbox_and_abox_structure(engine) -> None:
    client = TestClient(_fixed_app(engine))

    response = client.get("/ontology")

    assert response.status_code == 200
    body = response.json()
    assert body["config"]["tbox"] == "examples/chinook/tbox.yaml"
    assert body["config"]["abox"] == "configured"
    assert body["readiness"]["ok"] is True
    assert body["tbox"]["summary"]["object_types"] == 10
    assert body["tbox"]["summary"]["properties"] == 65
    assert any(domain["name"] == "catalog" for domain in body["tbox"]["domains"])
    track = next(concept for concept in body["tbox"]["concepts"] if concept["name"] == "Track")
    assert track["source"] == "chinook.track"
    assert track["key"] == ["track_id"]
    assert any(prop["name"] == "unit_price" for prop in track["properties"])
    assert any(link["name"] == "album" and link["target"] == "Album" for link in track["links"])
    assert body["abox"]["summary"]["tables"] >= 10
    table = next(table for table in body["abox"]["tables"] if table["name"] == "track")
    assert "columns" in table
    assert "foreign_keys" in table
    assert "source_role" not in table
    assert "samples" not in table["columns"][0]
    assert "Track" in table["mapped_concepts"]


def test_ontology_endpoint_serializes_v4_link_display_metadata_without_bindings(engine) -> None:
    """The browser receives semantic v4 Link data, never physical bindings."""
    body = TestClient(_fixed_app(engine)).get("/ontology").json()
    track = next(concept for concept in body["tbox"]["concepts"] if concept["name"] == "Track")
    album = next(link for link in track["links"] if link["name"] == "album")

    assert album["multiplicity"] == {
        "targets_per_source": "zero_or_one",
        "sources_per_target": "zero_or_many",
    }
    assert album["inverse"] == {
        "name": "tracks",
        "description": "Tracks on this album.",
        "aliases": [],
    }
    assert "cardinality" not in album
    assert "source" not in album
    assert "binding" not in album


def test_ontology_link_renderer_formats_v4_objects_and_keeps_legacy_shapes() -> None:
    """Relationship cells must never stringify a v4 Link object as [object Object]."""
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")

    assert "function formatLinkMultiplicity(link)" in source
    assert '`targets/source: ${targetsPerSource ?? "—"}`' in source
    assert '`sources/target: ${sourcesPerTarget ?? "—"}`' in source
    assert "function formatLinkInverse(inverse)" in source
    assert "inverse.name" in source
    assert "inverse.description" in source
    assert "inverse.aliases" in source
    assert '["name", "multiplicity", "target", "inverse", "description"]' in source
    assert "formatLinkMultiplicity(l)" in source
    assert "formatLinkInverse(l.inverse)" in source
    assert "link?.cardinality" in source  # legacy payload fallback
    assert "l.inverse || \"—\"" not in source


def test_ontology_endpoint_returns_read_only_rule_metadata(engine) -> None:
    app, created_services = _app_with_rules(engine)
    response = TestClient(app).get("/ontology")

    assert response.status_code == 200
    body = response.json()
    assert body["tbox"]["summary"]["rules"] == 2
    rule = next(rule for rule in body["tbox"]["rules"] if rule["name"] == "high_value_invoice")
    assert rule == {
        "name": "high_value_invoice",
        "code": "INV-100",
        "display_name": "High-value invoice",
        "purpose": "Identify invoices that merit review.",
        "definition": "An invoice is high-value when its recorded total is at least 100.00.",
        "aliases": ["large invoice"],
        "domains": ["sales"],
    }
    assert created_services  # the route built its read-only service lazily


def test_ontology_rule_payload_discloses_definition_without_credentials(engine) -> None:
    app, _ = _app_with_rules(engine)

    payload = TestClient(app).get("/ontology").text.lower()

    assert "recorded total is at least 100.00" in payload
    assert "implementation" not in payload
    assert "postgresql+psycopg" not in payload
    assert ":oda@" not in payload
    assert "sk-test" not in payload


def test_ontology_rules_dom_contract_exists() -> None:
    page = Path("src/oda/transport/web/static/index.html").read_text(encoding="utf-8")
    source = Path("src/oda/transport/web/static/app.js").read_text(encoding="utf-8")
    styles = Path("src/oda/transport/web/static/style.css").read_text(encoding="utf-8")

    assert 'data-ontology-tab="rules"' in page
    assert 'id="ontology-rules"' in page
    assert "function renderRulesBrowser" in source
    assert "rule.definition" in source
    assert "rule.purpose" in source
    assert "rule.aliases" in source
    assert "semantic-only" not in source
    assert "ontology-rule-state" not in source
    assert ".ontology-rule-state" not in styles


def test_config_apply_updates_and_drops_sessions(engine) -> None:
    app = _fixed_app(engine, "hello")
    client = TestClient(app)
    client.post("/ask", json={"session_id": "s1", "question": "hi"})
    assert "s1" in app.state.sessions

    response = client.post("/config", json={"tbox": "examples/chinook/tbox.yaml", "abox": "postgresql+psycopg://u@h/d"})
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
        return OdaService(load_tbox("examples/chinook/tbox.yaml"), engine)

    def chat_factory(chat_cfg):
        from oda.agent import ChatClient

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
