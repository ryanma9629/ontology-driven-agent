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

    def run(request, callback, *, invocation_id=None, decision=False):
        resolved = registry.resolve_identity(api_key(request))
        if resolved is None:
            header = request.headers.get("authorization", "")
            if invocation_id is None or registry.employee_auth is None or not header.lower().startswith("bearer "):
                raise OdaError("permission_denied", "Invalid or missing reviewer credential")
            employee = registry.employee_auth.verify(header[7:].strip())
            service = registry.resolve_tenant(employee.tenant_id)
            if service is None:
                raise OdaError("permission_denied", "Action tenant is unavailable")
            action_id = service.protected_review_action_id(invocation_id, actor=employee.owner_actor())
            actor = registry.employee_auth.require_review_permission(employee, action_id)
        else:
            if decision:
                raise OdaError("permission_denied", "Approval decisions require a verified employee reviewer")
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
        return run(request, lambda service, actor: service.review_action_invocation(invocation_id, actor=actor),
                   invocation_id=invocation_id)

    @router.post("/{invocation_id}/decision")
    @guard
    def decide_invocation(request: Request, invocation_id: UUID, req: ActionDecisionRequest) -> dict:
        return run(request, lambda service, actor: service.decide_action_invocation(invocation_id, req.decision, actor=actor),
                   invocation_id=invocation_id, decision=True)

    return router
