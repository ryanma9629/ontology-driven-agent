"""One transport-neutral Action lifecycle; no legacy write bypass or preview writes."""

from datetime import datetime, timezone
from typing import Callable

import sqlalchemy as sa

from ...errors import OdaError
from .contracts import ActionActor, ActionInspection, ActionPreview, ActionResult, InvocationRecord, InvokeActionRequest
from .http import HttpActionAdapter, HttpActionExecutor, HttpReconciler
from .policy import ActionPolicy, ApprovalService
from .sql_provider import SqlActionProvider, SqlActionProviderFactory
from .store import InvocationStore
from .validation import resolve_action, validate_intent, validate_replay


class ActionOperations:
    def __init__(self, *, tbox, schema_ver: str, engine: sa.Engine, tenant: str,
                 policy: ActionPolicy, emit: Callable, limits=None,
                 sql_provider: SqlActionProvider | None = None,
                 sql_provider_factory: SqlActionProviderFactory | None = None) -> None:
        self.tbox, self.schema_ver, self.tenant = tbox, schema_ver, tenant
        self.store, self.policy, self.emit = InvocationStore(engine), policy, emit
        self.limits = limits
        self.http_client = None
        self.http_secrets: dict[str, str] = {}
        self.http_adapters: dict[str, HttpActionAdapter] = {}
        self.approvals = ApprovalService(policy, self.store, resolve_current=self.resolve)
        options = {} if limits is None else {
            "statement_timeout_ms": limits.statement_timeout_ms,
            "lock_timeout_ms": limits.lock_timeout_ms,
            "max_affected_rows": limits.max_affected_rows,
            "max_output_bytes": limits.max_output_bytes,
        }
        self._sql_provider = sql_provider or (
            sql_provider_factory(
                engine,
                store=self.store,
                policy=self.policy,
                resolve_current=self.resolve,
                **options,
            )
            if sql_provider_factory is not None
            else None
        )

    def configure_http(self, *, client, secrets=None, adapters=None) -> None:
        """Install deployment-owned HTTP provider dependencies once at startup."""
        self.http_client = client
        self.http_secrets = dict(secrets or {})
        self.http_adapters = dict(adapters or {})

    def reconcile_http(self, actor: ActionActor, *, now=None, limit: int = 100) -> dict[str, int]:
        """Trusted operational API; it is deliberately not an Agent tool."""
        return HttpReconciler(
            self.store.engine, self.store, self.policy, resolve_current=self.resolve,
            adapters=self.http_adapters,
        ).run_once(actor, now=now, limit=limit)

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

    def invoke(self, request: InvokeActionRequest, actor: ActionActor) -> ActionResult:
        if actor.tenant_id != self.tenant:
            raise OdaError("permission_denied", "Action tenant does not match this service")
        try:
            result = self._invoke(request, actor)
            self.emit("invoke_action", mode=request.mode, action=result.action,
                      invocation_id=str(result.invocation_id), status=result.status, effect_state=result.effect_state)
            return result
        except (sa.exc.NoSuchTableError, sa.exc.NoSuchColumnError) as exc:
            raise OdaError("action_configuration_error", "Action metadata is not ready; run oda actions migrate") from exc

    def _invoke(self, request, actor):
        if request.invocation_id is not None:
            record = self.store.get(actor, request.invocation_id)
            self.policy.require(actor, f"{record.concept}.{record.action_name}", request.mode)
            if request.mode == "status":
                return to_public_result(record, mode=request.mode)
        else:
            self.policy.require(actor, f"{request.concept}.{request.action}", request.mode)
            record = self.store.lookup_key(actor, request.idempotency_key) if request.idempotency_key else None
            if record is not None:
                validate_replay(request, record)
            else:
                resolved = self.resolve(actor.tenant_id, request.concept, request.action)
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
                record = self.store.reserve(intent, inspection)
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
                    record = self.store.mark_ready(actor, record.invocation_id)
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


def to_public_result(record: InvocationRecord, *, mode, now=None) -> ActionResult:
    """Pure projection: status never inspects, migrates, renews, or executes."""
    status, effect = record.status, record.effect_state
    if (status in {"prepared", "pending_approval", "ready"} and record.expires_at is not None
            and record.expires_at <= (now or datetime.now(timezone.utc))):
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
                        updated_at=record.updated_at, expires_at=record.expires_at,
                        approval={"status": "denied" if status == "denied" else "approved" if record.reviewed_by else
                                  ("pending" if status == "pending_approval" else "not_requested")},
                        preview=preview, result=receipt.get("result"),
                        result_available=bool(receipt.get("result_available")), error=record.error, next_step=next_step)
