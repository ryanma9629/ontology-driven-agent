"""Web UI for the demo agent (``ontoda web``): chat pane + trace pane.

The app is built around factories so the T-Box / A-Box / chat / embedding
settings are all editable from the page: nothing is constructed at startup
(lazy build), and applying a config rebuilds the service + chat client and
drops all sessions. ``uv run ontoda web`` therefore always starts, with the
settings resolvable in the browser.

A browser tab drives its own in-memory ``Conversation`` (one per
``session_id``); its trace events stream over SSE. Sessions are ephemeral
(ADR-0009).
"""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import AgentConfig
from .demo import ChatClient, Conversation
from .service import OntodaService

ServiceFactory = Callable[[str, str, dict], OntodaService]
ChatFactory = Callable[[dict], ChatClient]


class _Session:
    def __init__(self, conversation: Conversation) -> None:
        self.conversation = conversation
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.busy = False


def iter_events(session: _Session, timeout: float = 15.0):
    """SSE body generator: yield queued events, keepalive when idle."""
    yield 'data: {"type": "connected"}\n\n'
    while True:
        try:
            event = session.events.get(timeout=timeout)
            yield f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
        except queue.Empty:
            yield ": keepalive\n\n"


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
    static_dir = static_dir or (Path(__file__).parent / "web_static")
    app = FastAPI()
    state: dict[str, Any] = {
        "config": dict(defaults),
        "service": None,
        "chat": None,
        "sessions": {},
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

    def _ensure_built() -> None:
        if state["service"] is None:
            _build(state["config"])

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
                    "checks": session.conversation.last_checks,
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

    @app.post("/config")
    def apply_config(payload: dict) -> JSONResponse:
        new_cfg = _merge(state["config"], payload)
        try:
            _build(new_cfg)
        except Exception as exc:  # noqa: BLE001 — report to the page
            return JSONResponse({"ok": False, "error": str(exc)[:500]}, status_code=400)
        state["config"] = new_cfg
        with sessions_lock:
            state["sessions"].clear()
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
    def events(session_id: str) -> StreamingResponse:
        session = _get_session(session_id)
        return StreamingResponse(iter_events(session), media_type="text/event-stream")

    app.state.sessions = state["sessions"]  # test hook
    return app
