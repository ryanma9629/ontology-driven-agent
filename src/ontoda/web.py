"""Web UI for the demo agent (``ontoda web``): a chat pane + a trace pane.

A browser tab drives its own in-memory ``Conversation`` (one per
``session_id``). The conversation runs in a worker thread; its trace events
``(kind, payload)`` are marshalled onto a per-session queue and streamed to
the browser over SSE (Server-Sent Events). Sessions are ephemeral — refresh
the tab and the conversation resets (ADR-0009: the service holds no memory).
"""

from __future__ import annotations

import json
import queue
import threading
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import AgentConfig
from .demo import ChatClient, Conversation
from .service import OntodaService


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
    service: OntodaService,
    chat_client: ChatClient,
    agent_config: Optional[AgentConfig] = None,
    static_dir: Optional[Path] = None,
) -> FastAPI:
    """Build the FastAPI app: static UI + /ask + SSE /events."""
    static_dir = static_dir or (Path(__file__).parent / "web_static")
    app = FastAPI()
    sessions: dict[str, _Session] = {}
    sessions_lock = threading.Lock()

    def _get_session(session_id: str) -> _Session:
        with sessions_lock:
            session = sessions.get(session_id)
            if session is None:
                # The trace callback must reach the session's queue, but the
                # session doesn't exist until the Conversation is built — so
                # capture a mutable box and fill it after construction.
                box: dict[str, _Session] = {}

                def emit(kind: str, payload: dict) -> None:
                    box["session"].events.put(
                        {"type": "trace", "kind": kind, "payload": payload}
                    )

                session = _Session(
                    Conversation(
                        service,
                        chat_client,
                        trace=emit,
                        agent_config=agent_config,
                    )
                )
                box["session"] = session
                sessions[session_id] = session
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
            session.events.put(
                {"type": "error", "message": str(exc)[:500]}
            )
        finally:
            session.busy = False

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(static_dir / "index.html")

    app.mount("/static", StaticFiles(directory=static_dir), name="static")

    @app.post("/ask")
    def ask(payload: dict) -> JSONResponse:
        session_id = payload.get("session_id")
        question = (payload.get("question") or "").strip()
        if not session_id:
            return JSONResponse({"ok": False, "error": "missing session_id"}, status_code=400)
        if not question:
            return JSONResponse({"ok": False, "error": "empty question"}, status_code=400)
        session = _get_session(session_id)
        if session.busy:
            return JSONResponse({"ok": False, "error": "busy"}, status_code=409)
        session.busy = True
        threading.Thread(target=_run, args=(session, question), daemon=True).start()
        return JSONResponse({"ok": True})

    @app.get("/events")
    def events(session_id: str) -> StreamingResponse:
        session = _get_session(session_id)
        return StreamingResponse(iter_events(session), media_type="text/event-stream")

    app.state.sessions = sessions  # test hook: inspect per-session queues
    return app
