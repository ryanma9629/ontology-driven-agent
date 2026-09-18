"""Trusted Action authorization rules.

The policy receives an already-authenticated ``ActionActor``.  It never
accepts an actor, approval state, or privilege from Action tool arguments.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from ...errors import OdaError
from .contracts import ActionActor, ActionMode, InvocationRecord, ResolvedAction
from .store import InvocationStore


@dataclass(frozen=True)
class ActionValidityPeriod:
    approval_seconds: int = 900
    execution_seconds: int | None = None


def action_validity_periods(raw: Mapping[str, Mapping[str, int]] | None) -> dict[str, ActionValidityPeriod]:
    if raw is not None and not isinstance(raw, Mapping):
        raise ValueError("Action validity periods must map Action IDs to period mappings")
    periods = {}
    for action_id, values in (raw or {}).items():
        if not isinstance(action_id, str) or not action_id.strip() or not isinstance(values, Mapping):
            raise ValueError("Action validity periods require Action IDs and period mappings")
        if set(values) - {"approval_seconds", "execution_seconds"}:
            raise ValueError(f"Action validity periods for {action_id} have unsupported fields")
        if any(type(value) is not int or value <= 0 for value in values.values()):
            raise ValueError(f"Action validity periods for {action_id} must be positive integer seconds")
        periods[action_id] = ActionValidityPeriod(**values)
    return periods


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
        review_separation_of_duties: Iterable[str] = (),
        validity_periods: Mapping[str, Mapping[str, int]] | None = None,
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
        self._review_separation_of_duties = frozenset(review_separation_of_duties)
        self._validity_periods = action_validity_periods(validity_periods)

    def approval_seconds(self, action_id: str) -> int:
        return self._validity_periods.get(action_id, ActionValidityPeriod()).approval_seconds

    def execution_seconds(self, action_id: str) -> int | None:
        return self._validity_periods.get(action_id, ActionValidityPeriod()).execution_seconds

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
        if actor.calling_principal_id is not None and actor.authorized_review_action == action_id:
            return
        if actor.principal_id not in self._reviewers:
            raise OdaError("permission_denied", f"principal is not allowed to review {action_id}")

    def require_invocation_review(self, actor: ActionActor, record: InvocationRecord, *, decision: bool = False) -> None:
        action_id = f"{record.concept}.{record.action_name}"
        if record.actor.calling_principal_id is not None:
            if actor.calling_principal_id is None and not decision:
                self.require_review(actor, action_id)
                return
            if actor.calling_principal_id is None or actor.authorized_review_action != action_id:
                raise OdaError("permission_denied", "Employee-owned Action requires an eligible employee reviewer")
            if (decision and action_id in self._review_separation_of_duties
                    and actor.principal_id == record.actor.principal_id):
                raise OdaError("permission_denied", "Requesting user cannot review this Action")
        else:
            self.require_review(actor, action_id)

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
        self._policy.require_invocation_review(actor, record, decision=True)
        if record.status != "pending_approval":
            raise OdaError("conflict", "Action invocation has already been decided")
        current = self._resolve_current(actor.tenant_id, record.concept, record.action_name)
        return self._store.decide_review(
            actor, record, decision, current=current, now=now,
            execution_seconds=self._policy.execution_seconds(current.action_id),
        )
