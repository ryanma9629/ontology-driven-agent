"""One transport-neutral Action lifecycle; no legacy write bypass or preview writes."""

from datetime import datetime, timezone
from typing import Callable

import sqlalchemy as sa

from ...errors import OdaError
from .contracts import ActionActor, ActionInspection, ActionPreview, ActionResult, InvocationRecord, InvokeActionRequest
from .http import HttpActionAdapter, HttpActionExecutor, HttpReconciler
from .policy import ActionPolicy, ApprovalService
from .sql_provider import SqlActionProvider
from .store import InvocationStore
from .validation import resolve_action, validate_intent, validate_replay


class ActionInvocationOperations:
    """Coordinate one tenant's durable Action Invocation lifecycle."""

    def __init__(
        self,
        *,
        tbox,
        schema_ver: str,
        tenant: str,
        store: InvocationStore,
        policy: ActionPolicy,
        emit: Callable,
        limits=None,
        sql_provider: SqlActionProvider | None = None,
        http_client=None,
        http_secrets=None,
        http_adapters=None,
        require_employee_for_writes: bool = False,
    ) -> None:
        self.tbox, self.schema_ver, self.tenant = tbox, schema_ver, tenant
        self.store, self.policy, self.emit = store, policy, emit
        self.limits = limits
        self.http_client = http_client
        self.http_secrets: dict[str, str] = dict(http_secrets or {})
        self.http_adapters: dict[str, HttpActionAdapter] = dict(http_adapters or {})
        self._approvals = ApprovalService(policy, store, resolve_current=self.resolve)
        self._sql_provider = sql_provider
        self.require_employee_for_writes = require_employee_for_writes

    def configure_sql_provider(self, provider: SqlActionProvider) -> None:
        """Install the deployment-owned SQL provider during service composition."""
        self._sql_provider = provider

    def reconcile_http(self, actor: ActionActor, *, now=None, limit: int = 100) -> dict[str, int]:
        """Trusted operational API; it is deliberately not an Agent tool."""
        self._require_tenant(actor)
        return HttpReconciler(
            self.store.engine, self.store, self.policy, resolve_current=self.resolve,
            adapters=self.http_adapters,
        ).run_once(actor, now=now, limit=limit)

    def review(self, actor: ActionActor, invocation_id) -> dict:
        self._require_tenant(actor)
        record = self.store.get_for_review(actor.tenant_id, invocation_id)
        self.policy.require_invocation_review(actor, record)
        return {
            **to_public_result(record, mode="status").model_dump(mode="json"),
            "requester": record.actor.principal_id,
            **({"calling_principal": record.actor.calling_principal_id}
               if record.actor.calling_principal_id is not None else {}),
            "args": record.args,
            "reviewed_by": record.reviewed_by,
            "reviewed_at": record.reviewed_at.isoformat() if record.reviewed_at else None,
        }

    def list_for_review(self, actor: ActionActor, *, status=None, limit: int = 100) -> list[dict]:
        self._require_reviewer(actor)
        records = self.store.list_for_review(actor.tenant_id, status=status, limit=limit)
        return [
            {
                **to_public_result(record, mode="status").model_dump(mode="json"),
                "requester": record.actor.principal_id,
                **({"calling_principal": record.actor.calling_principal_id}
                   if record.actor.calling_principal_id is not None else {}),
                "args": record.args,
            }
            for record in records
        ]

    def decide(self, actor: ActionActor, invocation_id, decision: str) -> dict:
        self._require_tenant(actor)
        if self.require_employee_for_writes:
            record = self.store.get_for_review(actor.tenant_id, invocation_id)
            if record.actor.calling_principal_id is None:
                raise OdaError("permission_denied", "Service-owned invocations cannot receive new employee approval")
        record = self._approvals.decide(actor, invocation_id, decision)
        return to_public_result(record, mode="status").model_dump(mode="json")

    def protected_review_action_id(self, actor: ActionActor, invocation_id) -> str:
        self._require_tenant(actor)
        record = self.store.get_for_review(actor.tenant_id, invocation_id)
        if record.actor.calling_principal_id is None:
            raise OdaError("permission_denied", "Employee review requires an employee-owned invocation")
        return f"{record.concept}.{record.action_name}"

    def _require_reviewer(self, actor: ActionActor) -> None:
        self._require_tenant(actor)
        self.policy.require_review(actor, "Action invocations")

    def _require_tenant(self, actor: ActionActor) -> None:
        if actor.tenant_id != self.tenant:
            raise OdaError("permission_denied", "Action tenant does not match this service")

    def resolve(self, tenant, concept, action):
        if tenant != self.tenant:
            raise OdaError("permission_denied", "Action tenant does not match this service")
        action_id = f"{concept}.{action}"
        definition = self.tbox.object_types.get(concept)
        action_def = definition.actions.get(action) if definition is not None else None
        adapter = self.http_adapters.get(action_id)
        adapter_version = (adapter.version if adapter is not None else "http-unconfigured-v1") \
            if action_def is not None and action_def.effect == "http" else "builtin-v1"
        return resolve_action(self.tbox, self.schema_ver, concept, action, adapter_version=adapter_version)

    def owned_action_id(self, actor: ActionActor, invocation_id) -> str:
        """Resolve an employee-owned Action without disclosing another owner's intent."""
        self._require_tenant(actor)
        record = self.store.get(actor, invocation_id)
        if actor.calling_principal_id is None or record.actor.calling_principal_id is None:
            raise OdaError("permission_denied", "Action invocation is not employee-owned")
        return f"{record.concept}.{record.action_name}"

    def invoke(self, request: InvokeActionRequest, actor: ActionActor) -> ActionResult:
        self._require_tenant(actor)
        try:
            result = self._invoke(request, actor)
            self.emit("invoke_action", mode=request.mode, action=result.action,
                      invocation_id=str(result.invocation_id), status=result.status, effect_state=result.effect_state)
            return result
        except (sa.exc.NoSuchTableError, sa.exc.NoSuchColumnError) as exc:
            raise OdaError("action_configuration_error", "Action metadata is not ready; run oda actions migrate") from exc

    def require_public_write_identity(self, request: InvokeActionRequest, actor: ActionActor) -> None:
        if request.mode == "status" or actor.calling_principal_id is not None:
            return
        if request.invocation_id is not None:
            record = self.store.get(actor, request.invocation_id)
            concept, action = record.concept, record.action_name
        else:
            concept, action = request.concept, request.action
        self._require_employee_for_write(actor, concept, action, enforce=True)

    def _invoke(self, request, actor):
        if request.invocation_id is not None:
            record = self.store.get(actor, request.invocation_id)
            if request.mode != "status":
                self._require_employee_for_write(actor, record.concept, record.action_name)
            self.policy.require(actor, f"{record.concept}.{record.action_name}", request.mode)
            if request.mode == "status":
                return to_public_result(record, mode=request.mode)
        else:
            self._require_employee_for_write(actor, request.concept, request.action)
            self.policy.require(actor, f"{request.concept}.{request.action}", request.mode)
            record = self.store.lookup_key(actor, request.idempotency_key) if request.idempotency_key else None
            if record is not None:
                validate_replay(request, record)
            else:
                resolved = self.resolve(actor.tenant_id, request.concept, request.action)
                is_write = bool(resolved.action.sql and resolved.action.sql.write) or bool(
                    resolved.action.http and resolved.action.http.write
                )
                approval_seconds = (
                    self.policy.approval_seconds(resolved.action_id)
                    if is_write and not self.policy.is_preauthorized(actor, resolved.action_id) else 900
                )
                if (resolved.action.effect == "http" and resolved.action.http is not None
                        and resolved.action.http.write
                        and (approval_seconds > 900 or self.policy.execution_seconds(resolved.action_id) is not None)):
                    adapter = self.http_adapters.get(resolved.action_id)
                    if adapter is None or type(adapter).validate_frozen_target is HttpActionAdapter.validate_frozen_target:
                        raise OdaError(
                            "action_configuration_error",
                            "Extended HTTP validity periods require a deployment adapter with fresh target validation",
                        )
                intent = validate_intent(actor, request, resolved)
                if resolved.action.effect == "sql":
                    if self._sql_provider is None:
                        raise OdaError(
                            "unsupported_capability",
                            "the configured A-Box backend does not support SQL Actions",
                        )
                    inspection = self._sql_provider.inspect(resolved, intent)
                else:
                    adapter = self.http_adapters.get(resolved.action_id)
                    inspection = adapter.inspect(resolved, intent) if adapter is not None else ActionInspection(
                        allowed=True,
                        preview=ActionPreview(
                            available=False,
                            limitation="This HTTP Action has no deployment-provided adapter or preview.",
                        ),
                    )
                record = self.store.reserve(
                    intent, inspection,
                    approval_seconds=approval_seconds,
                )
        if request.mode == "preview":
            return to_public_result(record, mode=request.mode)
        if record.status not in {"prepared", "pending_approval", "ready"}:
            return to_public_result(record, mode=request.mode)
        if to_public_result(record, mode="status").status == "expired":
            record = self.store.reject_before_dispatch(record, code="action_expired", status="expired")
            return to_public_result(record, mode=request.mode)
        try:
            resolved = self.resolve(actor.tenant_id, record.concept, record.action_name)
        except OdaError as exc:
            if exc.code != "unknown_concept":
                raise
            record = self.store.reject_before_dispatch(record, code="schema_drift")
            return to_public_result(record, mode=request.mode)
        if (resolved.schema_ver, resolved.execution_ver) != (record.schema_ver, record.execution_ver):
            record = self.store.reject_before_dispatch(record, code="schema_drift")
            return to_public_result(record, mode=request.mode)
        if resolved.action.effect == "http":
            adapter = self.http_adapters.get(resolved.action_id)
            if adapter is None or self.http_client is None:
                record = self.store.reject_before_dispatch(record, code="action_configuration_error")
                return to_public_result(record, mode=request.mode)
        elif resolved.action.effect != "sql":
            record = self.store.reject_before_dispatch(record, code="action_configuration_error")
            return to_public_result(record, mode=request.mode)
        if not record.inspection or not record.inspection.get("allowed"):
            record = self.store.reject_before_dispatch(record, code="action_precondition_failed")
            return to_public_result(record, mode=request.mode)
        if record.status == "prepared":
            try:
                is_write = bool(resolved.action.sql and resolved.action.sql.write) or bool(
                    resolved.action.http and resolved.action.http.write
                )
                if is_write and not self.policy.is_preauthorized(actor, resolved.action_id):
                    record = self.store.request_review(record)
                else:
                    record = self.store.mark_ready(
                        actor, record.invocation_id,
                        execution_seconds=self.policy.execution_seconds(resolved.action_id) if is_write else None,
                    )
            except OdaError as exc:
                if exc.code != "conflict":
                    raise
                record = self.store.get(actor, record.invocation_id)
                if record.status == "prepared":
                    raise
        if record.status == "ready":
            claimed = self.store.claim(actor, record.invocation_id)
            if claimed is not None:
                if resolved.action.effect == "sql":
                    if self._sql_provider is None:
                        record = self.store.reject_before_dispatch(
                            claimed,
                            code="unsupported_capability",
                        )
                    else:
                        record = self._sql_provider.execute(actor, claimed)
                else:
                    options = {} if self.limits is None else {
                        "max_timeout_seconds": self.limits.max_http_timeout_seconds,
                        "max_response_bytes": self.limits.max_http_response_bytes,
                    }
                    record = HttpActionExecutor(
                        self.store.engine, self.store, self.policy, resolve_current=self.resolve,
                        adapter=adapter, client=self.http_client, secrets=self.http_secrets, **options,
                    ).run(actor, claimed)
            else:
                record = self.store.get(actor, record.invocation_id)
        return to_public_result(record, mode=request.mode)

    def _require_employee_for_write(self, actor: ActionActor, concept: str, action: str, *, enforce: bool = False) -> None:
        if not (self.require_employee_for_writes or enforce):
            return
        resolved = self.resolve(actor.tenant_id, concept, action)
        definition = resolved.action
        is_write = bool(definition.sql and definition.sql.write) or bool(definition.http and definition.http.write)
        if is_write and actor.calling_principal_id is None:
            raise OdaError("permission_denied", "A verified employee identity is required for write Actions")


def to_public_result(record: InvocationRecord, *, mode, now=None) -> ActionResult:
    """Pure projection: status never inspects, migrates, renews, or executes."""
    status, effect = record.status, record.effect_state
    deadline = record.execution_expires_at if status == "ready" and record.execution_expires_at else record.expires_at
    if (status in {"prepared", "pending_approval", "ready"} and deadline is not None
            and deadline <= (now or datetime.now(timezone.utc))):
        status, effect = "expired", "not_applied"
    inspection, receipt = record.inspection or {}, record.receipt or {}
    preview = inspection.get("preview") or {"available": False}
    if not inspection.get("allowed"):
        preview = {"available": False, "limitation": "The Action target or precondition is not available to this invocation."}
    preview = {key: preview[key] for key in ("available", "changes", "limitation") if key in preview}
    next_step = {
        "prepared": "Execute this invocation_id to continue; preparation made no business change.",
        "pending_approval": "Wait for a trusted review decision; approval itself does not execute the Action.",
        "ready": "Execute this invocation_id to continue.",
        "running": "Inspect status for this invocation_id; do not submit another mutation.",
        "unknown": "Inspect or reconcile this invocation; do not automatically retry the mutation.",
        "failed": "Inspect the failure before preparing any new invocation.",
        "denied": "This invocation was denied and cannot be executed.",
        "expired": "This invocation expired; prepare a new invocation if the operation is still wanted.",
        "succeeded": "The recorded operation is complete; its receipt may be replayed without redispatch.",
    }[status]
    return ActionResult(mode=mode, invocation_id=record.invocation_id, status=status, effect_state=effect,
                        action=f"{record.concept}.{record.action_name}", target=record.target_key,
                        schema_ver=record.schema_ver, execution_ver=record.execution_ver,
                        created_at=record.created_at, observed_at=record.inspected_at,
                        updated_at=record.updated_at, expires_at=deadline,
                        approval={"status": "denied" if status == "denied" else "approved" if record.reviewed_by else
                                  ("pending" if status == "pending_approval" else "not_requested")},
                        preview=preview, result=receipt.get("result"),
                        result_available=bool(receipt.get("result_available")), error=record.error, next_step=next_step)


# Kept as an alias for callers of the canonical pre-lifecycle import path.
ActionOperations = ActionInvocationOperations
