"""Adapt verified enterprise employees to the MCP HTTP authorization context."""

from __future__ import annotations

import asyncio
import hmac
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from ..abox.actions.contracts import InvokeActionRequest
from ..errors import OdaError
from ..runtime.action_auth import EnterpriseActionAuth, VerifiedEmployee


class EnterpriseTokenVerifier:
    def __init__(self, auth: EnterpriseActionAuth, *, service_api_key: str | None = None,
                 service_principal: str | None = None) -> None:
        self.auth = auth
        self.service_api_key = service_api_key
        self.service_principal = service_principal

    async def verify_token(self, token: str) -> AccessToken | None:
        if self.service_api_key is not None and hmac.compare_digest(token, self.service_api_key):
            return AccessToken(token=token, client_id=self.service_principal or "service", scopes=[],
                               claims={"kind": "service"})
        try:
            employee = await asyncio.to_thread(self.auth.verify, token)
        except OdaError:
            return None
        return AccessToken(
            token=token, client_id=employee.client_id, scopes=[], subject=employee.subject,
            claims={"iss": employee.issuer, "tenant_id": employee.tenant_id},
        )


def authorized_action_actor(auth: EnterpriseActionAuth, service, request: InvokeActionRequest):
    access_token = get_access_token()
    if access_token is not None and access_token.claims and access_token.claims.get("kind") == "service":
        return service.action_identity
    if access_token is None or access_token.subject is None or access_token.claims is None:
        raise OdaError("permission_denied", "Verified employee identity is required for MCP Actions")
    issuer = access_token.claims.get("iss")
    tenant_id = access_token.claims.get("tenant_id")
    if not isinstance(issuer, str) or not isinstance(tenant_id, str):
        raise OdaError("permission_denied", "MCP employee identity is incomplete")
    employee = VerifiedEmployee(issuer, access_token.subject, access_token.client_id, tenant_id)
    return auth.authorize_action(employee, service, request)
