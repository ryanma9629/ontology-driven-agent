"""Trusted administrative review; never an Agent tool or execution surface."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict

from ...errors import OdaError
from .envelope import guard


class ActionDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approve", "deny"]


def action_admin_router(registry, api_key) -> APIRouter:
    router = APIRouter(prefix="/admin/actions/invocations", tags=["Action administration"])

    def run(request, callback):
        resolved = registry.resolve_identity(api_key(request))
        if resolved is None:
            raise OdaError("permission_denied", "Invalid or missing API key")
        service, actor = resolved
        with service.admit_tool("action_admin"):
            return callback(service, actor)

    @router.get("")
    @guard
    def list_invocations(request: Request, status: str | None = None, limit: int = Query(default=100, ge=1, le=100)) -> dict:
        return run(request, lambda service, actor: service.list_action_invocations(actor=actor, status=status, limit=limit))

    @router.get("/{invocation_id}")
    @guard
    def review_invocation(request: Request, invocation_id: UUID) -> dict:
        return run(request, lambda service, actor: service.review_action_invocation(invocation_id, actor=actor))

    @router.post("/{invocation_id}/decision")
    @guard
    def decide_invocation(request: Request, invocation_id: UUID, req: ActionDecisionRequest) -> dict:
        return run(request, lambda service, actor: service.decide_action_invocation(invocation_id, req.decision, actor=actor))

    return router
