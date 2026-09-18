"""Verify enterprise employee tokens and Action decisions at the HTTP boundary."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass

import httpx

from ..abox.actions.contracts import ActionActor, ActionMode, InvokeActionRequest
from ..errors import OdaError


@dataclass(frozen=True)
class VerifiedEmployee:
    issuer: str
    subject: str
    client_id: str
    tenant_id: str

    def owner_actor(self) -> ActionActor:
        principal = "user:" + json.dumps([self.issuer, self.subject], separators=(",", ":"), ensure_ascii=False)
        return ActionActor(
            tenant_id=self.tenant_id,
            principal_id=principal,
            calling_principal_id=self.client_id,
        )

    def actor_for(self, action_id: str, mode: ActionMode) -> ActionActor:
        owner = self.owner_actor()
        return ActionActor(
            tenant_id=owner.tenant_id,
            principal_id=owner.principal_id,
            calling_principal_id=owner.calling_principal_id,
            authorized_action=action_id,
            authorized_mode=mode,
        )

    def reviewer_for(self, action_id: str) -> ActionActor:
        owner = self.owner_actor()
        return ActionActor(
            tenant_id=owner.tenant_id, principal_id=owner.principal_id,
            calling_principal_id=owner.calling_principal_id,
            authorized_review_action=action_id,
        )


class EnterpriseActionAuth:
    """Use OAuth token introspection and a deployment-owned permission endpoint."""

    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        introspection_url: str,
        permission_url: str,
        client_id: str,
        client_secret: str,
        permission_token: str,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not all((issuer, audience, client_id, client_secret, permission_token)):
            raise ValueError("enterprise Action authentication configuration is incomplete")
        if not all(url.startswith("https://") for url in (issuer, introspection_url, permission_url)):
            raise ValueError("enterprise Action authentication requires HTTPS endpoint URLs")
        self.issuer = issuer
        self.audience = audience
        self.introspection_url = introspection_url
        self.permission_url = permission_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.permission_token = permission_token
        self.http_client = http_client or httpx.Client(follow_redirects=False)

    def verify(self, token: str) -> VerifiedEmployee:
        if not token:
            raise OdaError("permission_denied", "Employee access token is required")
        try:
            response = self.http_client.post(
                self.introspection_url,
                data={"token": token},
                auth=(self.client_id, self.client_secret),
                timeout=5,
                follow_redirects=False,
            )
            response.raise_for_status()
            claims = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OdaError("permission_denied", "Employee token verification failed") from exc
        if not isinstance(claims, dict) or claims.get("active") is not True:
            raise OdaError("permission_denied", "Employee access token is invalid")
        audience = claims.get("aud")
        if isinstance(audience, str):
            audiences = {audience}
        elif isinstance(audience, list) and all(isinstance(item, str) for item in audience):
            audiences = set(audience)
        else:
            audiences = set()
        expiry = claims.get("exp")
        if (claims.get("iss") != self.issuer or self.audience not in audiences
                or isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or expiry <= time.time()):
            raise OdaError("permission_denied", "Employee access token is invalid")
        values = [claims.get(name) for name in ("sub", "client_id", "tenant_id")]
        if any(not isinstance(value, str) or not value.strip() for value in values):
            raise OdaError("permission_denied", "Employee access token is incomplete")
        return VerifiedEmployee(self.issuer, values[0], values[1], values[2])

    def require_permission(self, employee: VerifiedEmployee, action_id: str, mode: ActionMode) -> ActionActor:
        self._require_decision(employee, action_id, mode)
        return employee.actor_for(action_id, mode)

    def require_review_permission(self, employee: VerifiedEmployee, action_id: str) -> ActionActor:
        self._require_decision(employee, action_id, "review")
        return employee.reviewer_for(action_id)

    def authorize_action(self, employee: VerifiedEmployee, service, request: InvokeActionRequest) -> ActionActor:
        if employee.tenant_id != service.action_identity.tenant_id:
            raise OdaError("permission_denied", "Action tenant does not match this service")
        if request.mode == "preview" and request.concept is not None and request.action is not None:
            action_id = f"{request.concept}.{request.action}"
        elif request.mode in {"execute", "status"} and request.invocation_id is not None:
            action_id = service.owned_action_id(request.invocation_id, actor=employee.owner_actor())
        else:
            raise OdaError("permission_denied", "Employee Action requires preview or an owned invocation ID")
        return self.require_permission(employee, action_id, request.mode)

    def _require_decision(self, employee: VerifiedEmployee, action_id: str, mode: str) -> None:
        try:
            response = self.http_client.post(
                self.permission_url,
                json={
                    "tenant_id": employee.tenant_id,
                    "subject": employee.subject,
                    "client_id": employee.client_id,
                    "action": action_id,
                    "mode": mode,
                },
                headers={"Authorization": f"Bearer {self.permission_token}"},
                timeout=5,
                follow_redirects=False,
            )
            response.raise_for_status()
            decision = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OdaError("permission_denied", "Enterprise Action permission check failed") from exc
        if not isinstance(decision, dict) or decision.get("allow") is not True:
            raise OdaError("permission_denied", "Employee is not allowed to use this Action")
