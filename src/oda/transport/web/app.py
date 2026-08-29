"""Web UI for the demo agent (``oda demo --web``): chat pane + trace pane.

The app is built around factories so a declared scenario can switch the T-Box
/ A-Box binding while chat and embedding settings remain editable from the
page. Nothing is constructed at startup (lazy build), and applying either
configuration rebuilds the service + chat client and drops all sessions.

A browser tab drives its own in-memory ``Conversation`` (one per
``session_id``); its trace events stream over SSE. Sessions are ephemeral
(ADR-0009).
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

import sqlalchemy as sa
import yaml
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ...agent import ChatClient, Conversation
from ...abox.schema_profile import profile_database_schema
from ...application.service import OdaService
from ...runtime.config import AgentConfig
from .scenarios import DemoScenario, discover_demo_scenarios

ServiceFactory = Callable[[str, str, dict], OdaService]
ChatFactory = Callable[[dict], ChatClient]


def load_demo_question_regions(tbox_path: str | Path) -> list[dict[str, Any]]:
    """Load optional grouped demo questions beside a T-Box file.

    This is deliberately a presentation-only convenience. A missing or
    malformed file simply means the demo has no preset questions. Both the
    ``regions`` format and the evaluation-oriented ``sessions`` format are
    rendered as picker regions.
    """
    source = Path(tbox_path).parent / "demo_questions.yaml"
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    if not isinstance(raw, dict):
        return []

    result: list[dict[str, Any]] = []
    regions = raw.get("regions")
    if isinstance(regions, dict):
        candidates = regions.items()
    else:
        sessions = raw.get("sessions")
        if not isinstance(sessions, list):
            return []
        candidates = (
            (session.get("id"), session)
            for session in sessions
            if isinstance(session, dict)
        )

    for name, region in candidates:
        if not isinstance(name, str) or not isinstance(region, dict):
            continue
        questions = region.get("questions")
        if not isinstance(questions, list):
            continue
        items = []
        for index, item in enumerate(questions, 1):
            if isinstance(item, str):
                question_id, question = f"q{index}", item
            elif isinstance(item, dict):
                question_id = item.get("id") or f"q{index}"
                question = item.get("question")
            else:
                continue
            if isinstance(question, str) and question.strip():
                items.append({"id": str(question_id), "question": question.strip()})
        if items:
            result.append({"name": name, "questions": items})
    return result


class _Session:
    def __init__(self, conversation: Conversation) -> None:
        self.conversation = conversation
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.busy = False


async def iter_events(
    session: _Session,
    request: Optional[Request] = None,
    shutdown_requested: Optional[threading.Event] = None,
    timeout: float = 15.0,
    poll_interval: float = 0.1,
):
    """Yield SSE events without a blocking wait that delays cancellation.

    Browser tabs keep ``/events`` open for the lifetime of a session.  A
    synchronous ``Queue.get(timeout=15)`` makes Uvicorn wait up to 15 seconds
    for that stream when shutting down.  Polling the existing thread-safe
    queue from an async generator lets cancellation and client disconnects be
    observed promptly while preserving periodic keepalives.
    """
    yield 'data: {"type": "connected"}\n\n'

    keepalive_after = time.monotonic() + max(timeout, 0)
    while not (
        shutdown_requested is not None and shutdown_requested.is_set()
    ) and (request is None or not await request.is_disconnected()):
        try:
            event = session.events.get_nowait()
        except queue.Empty:
            now = time.monotonic()
            if now >= keepalive_after:
                yield ": keepalive\n\n"
                keepalive_after = now + max(timeout, 0)
            await asyncio.sleep(max(poll_interval, 0))
            continue
        yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"


def create_web_app(
    service_factory: ServiceFactory,
    chat_factory: ChatFactory,
    defaults: dict,
    agent_config: Optional[AgentConfig] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """Build the FastAPI app: static UI + /config + /ask + SSE /events.

    ``defaults`` is the initial editable config
    ``{tbox, abox, chat: {...}, embedding: {...}}`` shown by the page; it is
    not built until /ask or /config apply.
    """
    static_dir = static_dir or (Path(__file__).parent / "static")
    app = FastAPI()
    state: dict[str, Any] = {
        "config": dict(defaults),
        "service": None,
        "chat": None,
        "sessions": {},
        "shutdown_requested": threading.Event(),
    }
    sessions_lock = threading.Lock()

    def _merge(current: dict, patch: dict) -> dict:
        merged = {k: v for k, v in current.items()}
        for key in ("tbox", "abox"):
            if patch.get(key) is not None:
                merged[key] = patch[key]
        for group in ("chat", "embedding"):
            if isinstance(patch.get(group), dict):
                merged[group] = {**merged.get(group, {}), **patch[group]}
        return merged

    def _build(cfg: dict) -> None:
        """Construct the service + chat client from a config (may raise)."""
        service = service_factory(cfg["tbox"], cfg["abox"], cfg["embedding"])
        chat = chat_factory(cfg["chat"])
        state["service"] = service
        state["chat"] = chat

    def _apply_config(new_cfg: dict) -> None:
        """Build a new binding before publishing it and resetting sessions."""
        _build(new_cfg)
        state["config"] = new_cfg
        with sessions_lock:
            state["sessions"].clear()

    def _ensure_service_built() -> None:
        if state["service"] is None:
            state["service"] = service_factory(
                state["config"]["tbox"],
                state["config"]["abox"],
                state["config"]["embedding"],
            )

    def _ensure_built() -> None:
        if state["service"] is None or state["chat"] is None:
            _build(state["config"])

    def _masked_abox(value: str) -> str:
        try:
            sa.engine.make_url(value)
            return "configured"
        except Exception:  # noqa: BLE001 - config may be an unresolved placeholder
            return "configured" if value else ""

    def _scenario_payload(scenario: DemoScenario) -> dict[str, Any]:
        cfg = state["config"]
        return {
            "id": scenario.id,
            "name": scenario.name,
            "selected": scenario.tbox == cfg["tbox"] and scenario.abox == cfg["abox"],
        }

    def _tbox_payload(service: OdaService) -> dict:
        tbox = service.tbox
        concepts = []
        for name, object_type in tbox.object_types.items():
            concepts.append(
                {
                    "name": name,
                    "domain": object_type.domain,
                    "description": object_type.description,
                    "aliases": list(object_type.aliases),
                    "source": object_type.source,
                    "key": object_type.key_parts,
                    "title": object_type.title,
                    "properties": [
                        {
                            "name": property_name,
                            "type": property_def.type,
                            "description": property_def.description,
                            "source": property_def.source,
                            "aliases": list(property_def.aliases),
                        }
                        for property_name, property_def in object_type.properties.items()
                    ],
                    "links": [
                        {
                            "name": link_name,
                            "target": link.target,
                            **({"cardinality": link.cardinality} if link.cardinality is not None else {}),
                            **(
                                {"multiplicity": link.multiplicity.model_dump()}
                                if link.multiplicity is not None
                                else {}
                            ),
                            "inverse": (
                                link.inverse
                                if isinstance(link.inverse, str)
                                else link.inverse.model_dump()
                                if link.inverse is not None
                                else None
                            ),
                            "description": link.description,
                        }
                        for link_name, link in object_type.links.items()
                    ],
                    "actions": [
                        {
                            "name": action_name,
                            "description": action.description,
                            "effect": action.effect,
                            "write": bool(action.sql and action.sql.write)
                            or bool(action.http and action.http.write),
                            "idempotent": action.idempotent,
                            "inputs": list(action.inputs),
                            "outputs": list(action.outputs),
                        }
                        for action_name, action in object_type.actions.items()
                    ],
                }
            )

        rules = [
            {
                "name": name,
                "code": rule.code,
                "display_name": rule.name,
                "purpose": rule.purpose,
                "definition": rule.definition,
                "aliases": list(rule.aliases),
                "domains": list(rule.domains),
            }
            for name, rule in tbox.rules.items()
        ]

        return {
            "summary": {
                "domains": len(tbox.domains),
                "object_types": len(tbox.object_types),
                "properties": sum(len(ot.properties) for ot in tbox.object_types.values()),
                "links": sum(len(ot.links) for ot in tbox.object_types.values()),
                "actions": sum(len(ot.actions) for ot in tbox.object_types.values()),
                "rules": len(rules),
            },
            "domains": [
                {"name": name, "description": description}
                for name, description in tbox.domains.items()
            ],
            "concepts": concepts,
            "rules": rules,
        }

    def _abox_payload(service: OdaService) -> dict:
        report = profile_database_schema(
            service._engine,
            schemas=_tbox_source_schemas(service.tbox),
            include_views=True,
            sample_limit=0,
            profile_columns=False,
        )
        source_to_concepts: dict[str, list[str]] = {}
        for concept_name, object_type in service.tbox.object_types.items():
            source_to_concepts.setdefault(object_type.source, []).append(concept_name)
            source_to_concepts.setdefault(object_type.source.split(".")[-1], []).append(concept_name)
        tables = []
        for table in report["tables"]:
            qualified_name = f"{table['schema']}.{table['name']}"
            tables.append(
                {
                    **table,
                    "mapped_concepts": sorted(
                        {
                            *source_to_concepts.get(qualified_name, []),
                            *source_to_concepts.get(table["name"], []),
                        }
                    ),
                }
            )
        return {
            "source": report["source"],
            "schemas": report["schemas"],
            "summary": {
                "tables": report["summary"]["table_count"],
                "views": report["summary"]["view_count"],
                "columns": report["summary"]["column_count"],
                "foreign_keys": report["summary"]["foreign_key_count"],
            },
            "tables": tables,
        }

    def _tbox_source_schemas(tbox) -> list[str]:
        schemas: set[str] = set()
        for object_type in tbox.object_types.values():
            schemas.add(_source_schema(object_type.source))
            for link in object_type.links.values():
                if link.source is not None and link.source.join_table is not None:
                    schemas.add(_source_schema(link.source.join_table))
                if link.binding is not None and link.binding.through is not None:
                    schemas.add(_source_schema(link.binding.through.join_table))
        return sorted(schemas)

    def _source_schema(source: str) -> str:
        return source.split(".", 1)[0] if "." in source else "public"

    def _get_session(session_id: str) -> _Session:
        _ensure_built()
        with sessions_lock:
            session = state["sessions"].get(session_id)
            if session is None:
                box: dict[str, _Session] = {}

                def emit(kind: str, payload: dict) -> None:
                    box["session"].events.put(
                        {"type": "trace", "kind": kind, "payload": payload}
                    )

                session = _Session(
                    Conversation(
                        state["service"], state["chat"], trace=emit,
                        agent_config=agent_config,
                    )
                )
                box["session"] = session
                state["sessions"][session_id] = session
            return session

    def _run(session: _Session, question: str) -> None:
        try:
            answer = session.conversation.ask(question)
            session.events.put(
                {
                    "type": "answer",
                    "answer": answer,
                    "outcome": session.conversation.last_outcome,
                    "grounding": session.conversation.last_grounding,
                }
            )
        except Exception as exc:  # noqa: BLE001 — surface in the UI
            session.events.put({"type": "error", "message": str(exc)[:500]})
        finally:
            session.busy = False

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.get("/config")
    def get_config() -> JSONResponse:
        return JSONResponse({"config": state["config"], "defaults": defaults})

    @app.get("/demo-questions")
    def demo_questions() -> JSONResponse:
        return JSONResponse(
            {"regions": load_demo_question_regions(state["config"]["tbox"])}
        )

    @app.get("/scenarios")
    def scenarios() -> JSONResponse:
        return JSONResponse(
            {"scenarios": [_scenario_payload(item) for item in discover_demo_scenarios()]}
        )

    @app.post("/scenarios/{scenario_id}/select")
    def select_scenario(scenario_id: str) -> JSONResponse:
        scenario = next(
            (item for item in discover_demo_scenarios() if item.id == scenario_id),
            None,
        )
        if scenario is None:
            return JSONResponse({"ok": False, "error": "unknown scenario"}, status_code=404)
        new_cfg = _merge(state["config"], {"tbox": scenario.tbox, "abox": scenario.abox})
        try:
            _apply_config(new_cfg)
        except Exception as exc:  # noqa: BLE001 — surface invalid local scenario bindings in the UI
            return JSONResponse({"ok": False, "error": str(exc)[:500]}, status_code=400)
        return JSONResponse({"ok": True, "scenario": _scenario_payload(scenario)})

    @app.get("/ontology")
    def ontology() -> JSONResponse:
        try:
            _ensure_service_built()
            service = state["service"]
            payload = {
                "config": {
                    "tbox": state["config"]["tbox"],
                    "abox": _masked_abox(state["config"]["abox"]),
                },
                "readiness": service.readiness(),
                "tbox": _tbox_payload(service),
                "abox": _abox_payload(service),
            }
        except Exception as exc:  # noqa: BLE001 — report config/DB problems in the UI
            return JSONResponse({"ok": False, "error": str(exc)[:500]}, status_code=400)
        return JSONResponse(payload)

    @app.post("/config")
    def apply_config(payload: dict) -> JSONResponse:
        new_cfg = _merge(state["config"], payload)
        try:
            _apply_config(new_cfg)
        except Exception as exc:  # noqa: BLE001 — report to the page
            return JSONResponse({"ok": False, "error": str(exc)[:500]}, status_code=400)
        return JSONResponse({"ok": True, "config": new_cfg})

    @app.post("/ask")
    def ask(payload: dict) -> JSONResponse:
        session_id = payload.get("session_id")
        question = (payload.get("question") or "").strip()
        if not session_id:
            return JSONResponse({"ok": False, "error": "missing session_id"}, status_code=400)
        if not question:
            return JSONResponse({"ok": False, "error": "empty question"}, status_code=400)
        try:
            session = _get_session(session_id)
        except Exception as exc:  # noqa: BLE001 — config/DB problem at first ask
            return JSONResponse({"ok": False, "error": str(exc)[:500]}, status_code=400)
        if session.busy:
            return JSONResponse({"ok": False, "error": "busy"}, status_code=409)
        session.busy = True
        threading.Thread(target=_run, args=(session, question), daemon=True).start()
        return JSONResponse({"ok": True})

    @app.get("/events")
    async def events(request: Request, session_id: str) -> StreamingResponse:
        session = _get_session(session_id)
        return StreamingResponse(
            iter_events(
                session,
                request=request,
                shutdown_requested=state["shutdown_requested"],
            ),
            media_type="text/event-stream",
        )

    app.state.sessions = state["sessions"]  # test hook
    app.state.shutdown_requested = state["shutdown_requested"]
    return app
