"""Trusted Action authorization rules.

The policy receives an already-authenticated ``ActionActor``.  It never
accepts an actor, approval state, or privilege from Action tool arguments.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from uuid import UUID

from ...errors import OdaError
from .contracts import ActionActor, ActionMode, InvocationRecord, ResolvedAction
from .store import InvocationStore


class ActionPolicy:
    """Deployment-provided grants for Action modes and administrative roles."""

    def __init__(
        self,
        grants: Mapping[str, Mapping[str, Iterable[ActionMode]]] | None = None,
        *,
        preauthorized: Mapping[str, Iterable[str]] | None = None,
        reviewers: Iterable[str] = (),
        reconcilers: Iterable[str] = (),
        client_grants: Mapping[str, Mapping[str, Iterable[ActionMode]]] | None = None,
        employee_preauthorized: Iterable[str] = (),
    ) -> None:
        self._grants = {
            principal: {action: frozenset(modes) for action, modes in by_action.items()}
            for principal, by_action in (grants or {}).items()
        }
        self._preauthorized = {
            principal: frozenset(actions) for principal, actions in (preauthorized or {}).items()
        }
        self._reviewers = frozenset(reviewers)
        self._reconcilers = frozenset(reconcilers)
        self._client_grants = {
            client: {action: frozenset(modes) for action, modes in by_action.items()}
            for client, by_action in (client_grants or {}).items()
        }
        self._employee_preauthorized = frozenset(employee_preauthorized)

    def require(
        self,
        actor: ActionActor,
        action_id: str,
        mode: ActionMode,
        *,
        owner_principal_id: str | None = None,
    ) -> None:
        if owner_principal_id is not None and owner_principal_id != actor.principal_id:
            raise OdaError("permission_denied", "Action status is available only to the invocation owner")
        if actor.calling_principal_id is not None:
            client_modes = self._client_grants.get(actor.calling_principal_id, {}).get(action_id, frozenset())
            allowed = (mode in client_modes and actor.authorized_action == action_id
                       and actor.authorized_mode == mode)
        else:
            allowed = mode in self._grants.get(actor.principal_id, {}).get(action_id, frozenset())
        if not allowed:
            raise OdaError(
                "permission_denied",
                f"principal {actor.principal_id!r} is not allowed to {mode} {action_id}",
            )

    def is_preauthorized(self, actor: ActionActor, action_id: str) -> bool:
        if actor.calling_principal_id is not None:
            return action_id in self._employee_preauthorized
        return action_id in self._preauthorized.get(actor.principal_id, frozenset())

    def require_review(self, actor: ActionActor, action_id: str) -> None:
        if actor.principal_id not in self._reviewers:
            raise OdaError("permission_denied", f"principal is not allowed to review {action_id}")

    def require_reconcile(self, actor: ActionActor, action_id: str) -> None:
        if actor.principal_id not in self._reconcilers:
            raise OdaError("permission_denied", f"principal is not allowed to reconcile {action_id}")


class ApprovalService:
    """Trusted review service; a decision never calls a business provider."""

    def __init__(
        self, policy: ActionPolicy, store: InvocationStore, *,
        resolve_current: Callable[[str, str, str], ResolvedAction],
    ) -> None:
        self._policy = policy
        self._store = store
        self._resolve_current = resolve_current

    def decide(
        self, actor: ActionActor, invocation_id: UUID, decision: str, *, now: datetime | None = None,
    ) -> InvocationRecord:
        if decision not in {"approve", "deny"}:
            raise OdaError("validation_error", "Action decision must be approve or deny")
        record = self._store.get_for_review(actor.tenant_id, invocation_id)
        self._policy.require_review(actor, f"{record.concept}.{record.action_name}")
        if record.status != "pending_approval":
            raise OdaError("conflict", "Action invocation has already been decided")
        current = self._resolve_current(actor.tenant_id, record.concept, record.action_name)
        return self._store.decide_review(actor, record, decision, current=current, now=now)
