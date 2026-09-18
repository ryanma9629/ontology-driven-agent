"""Explicit, durable HTTP Action provider.

The T-Box supplies a fixed endpoint binding; deployment code supplies the
adapter that classifies downstream outcomes and optionally reconciles accepted
asynchronous work.  No path in this module retries a mutating request.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Literal

import httpx
import sqlalchemy as sa

from ...errors import OdaError
from .binding import has_valid_approval_binding
from .contracts import ActionActor, ActionInspection, ActionPreview, InvocationRecord, InvokeActionRequest, ResolvedAction
from .policy import ActionPolicy
from .store import InvocationStore
from .validation import request_fingerprint, validate_intent, validate_outputs


@dataclass(frozen=True)
class HttpResponse:
    """Bounded downstream response, excluding the URL and request headers."""

    status_code: int
    body: bytes | None
    headers: Mapping[str, str]

    def json_object(self) -> dict[str, Any]:
        if self.body is None:
            raise OdaError("output_validation_error", "Downstream response exceeds the configured output budget")
        try:
            parsed = json.loads(self.body)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OdaError("output_validation_error", "Downstream response is not a JSON object") from exc
        if not isinstance(parsed, dict):
            raise OdaError("output_validation_error", "Downstream response is not a JSON object")
        return parsed


@dataclass(frozen=True)
class HttpOutcome:
    """A deployment adapter's safe classification, never a raw response."""

    status: Literal["succeeded", "failed", "unknown", "running"]
    effect_state: Literal["applied", "not_applied", "unknown"]
    output: dict[str, Any] | None = None
    operation_handle: str | None = None
    error_code: str | None = None
    output_valid: bool = True

    @classmethod
    def succeeded(cls, output: dict[str, Any] | None = None, *, output_valid: bool = True) -> "HttpOutcome":
        return cls("succeeded", "applied", output=output, output_valid=output_valid)

    @classmethod
    def rejected(cls) -> "HttpOutcome":
        return cls("failed", "not_applied", error_code="action_rejected")

    @classmethod
    def unknown(cls) -> "HttpOutcome":
        return cls("unknown", "unknown", error_code="action_outcome_unknown")

    @classmethod
    def accepted(cls, operation_handle: str) -> "HttpOutcome":
        return cls("running", "unknown", operation_handle=operation_handle)


class HttpActionAdapter:
    """A deployment-registered classification and reconciliation contract.

    Subclasses may override ``inspect`` and ``reconcile`` with ordinary trusted
    code.  They are selected solely by a service-owned Action ID map, never by
    a tool argument or a T-Box import string.
    """

    version = "http-v1"
    idempotency_header: str | None = None

    def __init__(
        self,
        *,
        success_statuses: frozenset[int] = frozenset({200, 201, 204}),
        rejection_statuses: frozenset[int] = frozenset({400, 401, 403, 404, 409, 422}),
        accepted_statuses: frozenset[int] = frozenset(),
        operation_handle_field: str | None = None,
    ) -> None:
        self.success_statuses = success_statuses
        self.rejection_statuses = rejection_statuses
        self.accepted_statuses = accepted_statuses
        self.operation_handle_field = operation_handle_field
        if accepted_statuses and not operation_handle_field:
            raise ValueError("an asynchronous HTTP adapter requires operation_handle_field")

    def inspect(self, resolved: ResolvedAction, intent) -> ActionInspection:
        """Default preview validates intent only; it never calls a mutation endpoint."""
        return ActionInspection(
            allowed=True,
            preview=ActionPreview(
                available=False,
                limitation="This HTTP Action has no deployment-provided read-only preview.",
            ),
        )

    def validate_frozen_target(self, record: InvocationRecord, resolved: ResolvedAction) -> bool:
        """Read-only downstream reinspection required for extended HTTP validity."""
        return False

    def classify(self, response: HttpResponse, resolved: ResolvedAction) -> HttpOutcome:
        if response.status_code in self.success_statuses:
            if not resolved.action.outputs:
                return HttpOutcome.succeeded()
            try:
                output = response.json_object()
            except OdaError:
                return HttpOutcome.succeeded(output_valid=False)
            return HttpOutcome.succeeded(output)
        if response.status_code in self.rejection_statuses:
            return HttpOutcome.rejected()
        if response.status_code in self.accepted_statuses:
            body = response.json_object()
            handle = body.get(self.operation_handle_field or "")
            if not isinstance(handle, str) or not handle:
                return HttpOutcome.unknown()
            return HttpOutcome.accepted(handle)
        return HttpOutcome.unknown()

    def reconcile(self, record: InvocationRecord, resolved: ResolvedAction) -> HttpOutcome | None:
        """Return a definitive result, or None when the remote operation is still running."""
        return None


def installed_http_adapters() -> dict[str, HttpActionAdapter]:
    """Load deployment-installed adapters from a fixed package entry-point group.

    The caller never chooses code by tool argument, URL, or T-Box value. An
    installed package exports a zero-argument factory returning an explicit
    ``{\"Concept.action\": adapter}`` mapping. Direct service construction may
    pass the same mapping without using entry points.
    """
    from importlib.metadata import entry_points

    adapters: dict[str, HttpActionAdapter] = {}
    for entry_point in entry_points(group="oda.action_http_adapters"):
        factory = entry_point.load()
        mapping = factory()
        if not isinstance(mapping, Mapping):
            raise OdaError("action_configuration_error", "HTTP adapter entry point must return an Action-ID mapping")
        for action_id, adapter in mapping.items():
            if not isinstance(action_id, str) or not isinstance(adapter, HttpActionAdapter):
                raise OdaError("action_configuration_error", "HTTP adapter registration is invalid")
            if action_id in adapters:
                raise OdaError("action_configuration_error", "Multiple HTTP adapters are registered for one Action")
            adapters[action_id] = adapter
    return adapters


class HttpActionExecutor:
    """Dispatch one claimed HTTP invocation exactly once for this attempt."""

    def __init__(
        self,
        engine: sa.Engine,
        store: InvocationStore,
        policy: ActionPolicy,
        *,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        adapter: HttpActionAdapter,
        client: httpx.Client,
        secrets: Mapping[str, str],
        max_timeout_seconds: float = 30.0,
        max_response_bytes: int = 1024 * 1024,
    ) -> None:
        if store.engine is not engine:
            raise OdaError("action_configuration_error", "HTTP execution requires the ledger's database engine")
        self._engine, self._store, self._policy = engine, store, policy
        self._resolve_current, self._adapter, self._client = resolve_current, adapter, client
        self._secrets = secrets
        self._max_timeout_seconds, self._max_response_bytes = max_timeout_seconds, max_response_bytes

    def run(self, actor: ActionActor, claimed: InvocationRecord) -> InvocationRecord:
        prepared = self._preflight(actor, claimed)
        if isinstance(prepared, InvocationRecord):
            return prepared
        record, resolved = prepared
        try:
            self._check_deadlines(record)
            response = self._send(record, resolved)
            outcome = self._adapter.classify(response, resolved)
        except httpx.RequestError:
            outcome = HttpOutcome.unknown()
        except OdaError as exc:
            return self._settle(actor, record, HttpOutcome("failed", "not_applied", error_code=exc.code))
        return self._settle(actor, record, outcome, resolved=resolved)

    def _preflight(self, actor: ActionActor, claimed: InvocationRecord) -> tuple[InvocationRecord, ResolvedAction] | InvocationRecord:
        try:
            with self._engine.begin() as conn:
                record = self._store.lock_invocation(conn, actor, claimed.invocation_id)
                if record.status != "running" or record.attempt_token != claimed.attempt_token:
                    return record
                if record.provider_kind != "http":
                    raise OdaError("action_configuration_error", "This invocation does not belong to the HTTP provider")
                self._policy.require(actor, f"{record.concept}.{record.action_name}", "execute")
                resolved = self._resolve_current(actor.tenant_id, record.concept, record.action_name)
                if (resolved.schema_ver, resolved.execution_ver) != (record.schema_ver, record.execution_ver):
                    raise OdaError("schema_drift", "The Action definition has changed")
                if resolved.action.effect != "http" or resolved.action.http is None:
                    raise OdaError("action_configuration_error", "The invocation has no current HTTP execution binding")
                self._check_deadlines(record)
                if resolved.action.http.write:
                    if not has_valid_approval_binding(record):
                        raise OdaError("conflict", "The frozen approval binding is invalid")
                    if record.reviewed_by is None and not self._policy.is_preauthorized(actor, resolved.action_id):
                        raise OdaError("permission_denied", "The Action requires approval or current preauthorization")
                    if (record.execution_expires_at is not None
                            or (record.expires_at is not None
                                and (record.expires_at - record.created_at).total_seconds() > 900)):
                        try:
                            fresh = self._adapter.validate_frozen_target(record, resolved)
                        except Exception:
                            fresh = False
                        if fresh is not True:
                            raise OdaError("action_state_changed", "The external Action target is not freshly validated")
                intent = validate_intent(actor, InvokeActionRequest(
                    mode="execute", concept=record.concept, action=record.action_name,
                    key=record.target_key, args=record.args, idempotency_key=record.idempotency_key,
                    expected_schema_ver=record.schema_ver,
                ), resolved)
                if request_fingerprint(intent) != record.request_fingerprint:
                    raise OdaError("conflict", "The frozen Action intent no longer matches its binding")
                return record, resolved
        except OdaError as exc:
            return self._settle(actor, claimed, HttpOutcome("failed", "not_applied", error_code=exc.code))

    def _send(self, record: InvocationRecord, resolved: ResolvedAction) -> HttpResponse:
        effect = resolved.action.http
        assert effect is not None
        headers = dict(effect.headers)
        if effect.auth is not None:
            secret = self._secrets.get(effect.auth.from_)
            if not isinstance(secret, str) or not secret:
                raise OdaError("action_configuration_error", "HTTP Action credential is not configured")
            headers[effect.auth.header] = secret
        if effect.write:
            if not record.idempotency_key or not self._adapter.idempotency_header:
                raise OdaError("action_configuration_error", "HTTP write requires an adapter idempotency-header contract")
            headers[self._adapter.idempotency_header] = record.idempotency_key
        payload = _request_body(effect.body_template, _parameters(record))
        timeout = min(float(effect.timeout), self._max_timeout_seconds)
        with self._client.stream(
            effect.method, effect.url, headers=headers, json=payload, timeout=timeout, follow_redirects=False,
        ) as response:
            body = _bounded_body(response, self._max_response_bytes)
            return HttpResponse(response.status_code, body, response.headers)

    def _settle(
        self,
        actor: ActionActor,
        attempted: InvocationRecord,
        outcome: HttpOutcome,
        *,
        resolved: ResolvedAction | None = None,
    ) -> InvocationRecord:
        return self.settle(
            self._engine, self._store, self._policy, actor, attempted, outcome, resolved=resolved,
        )

    @staticmethod
    def settle(
        engine: sa.Engine,
        store: InvocationStore,
        policy: ActionPolicy,
        actor: ActionActor,
        attempted: InvocationRecord,
        outcome: HttpOutcome,
        *,
        resolved: ResolvedAction | None = None,
    ) -> InvocationRecord:
        """Durably settle a classified outcome without sending an HTTP request."""
        try:
            with engine.begin() as conn:
                current = store.lock_invocation(conn, actor, attempted.invocation_id)
                if current.status != "running" or current.attempt_token != attempted.attempt_token:
                    return current
                if outcome.status == "succeeded":
                    assert resolved is not None
                    if not outcome.output_valid:
                        return HttpActionExecutor._confirmed_invalid_output(store, conn, current)
                    try:
                        # The adapter deliberately exposes only declared public
                        # fields; arbitrary downstream JSON is never persisted.
                        raw_output = outcome.output or {}
                        declared_output = {
                            name: raw_output[name] for name in resolved.action.outputs if name in raw_output
                        }
                        result = validate_outputs(resolved, declared_output) if resolved.action.outputs else None
                    except OdaError:
                        return HttpActionExecutor._confirmed_invalid_output(store, conn, current)
                    return store.finish(
                        conn, current, status="succeeded", effect_state="applied",
                        receipt={"effect_state": "applied", "result": result, "result_available": result is not None,
                                 "downstream_confirmed": True},
                    )
                if outcome.status == "running":
                    return store.finish(
                        conn, current, status="running", effect_state="unknown",
                        receipt={"operation_handle": outcome.operation_handle, "result_available": False,
                                 "downstream_accepted": True},
                    )
                if outcome.status == "failed":
                    return store.finish(
                        conn, current, status="failed", effect_state="not_applied",
                        error=_error(outcome.error_code or "action_execution_failed", applied=False),
                    )
                return store.finish(
                    conn, current, status="unknown", effect_state="unknown",
                    error=_error("action_outcome_unknown", applied=None),
                )
        except Exception:
            raise OdaError(
                "action_outcome_unknown",
                "The HTTP Action outcome could not be recorded; inspect this invocation before any new execution.",
                details={"invocation_id": str(attempted.invocation_id)},
            ) from None

    def _confirmed_invalid_output(
        store: InvocationStore, conn: sa.Connection, record: InvocationRecord,
    ) -> InvocationRecord:
        return store.finish(
            conn, record, status="succeeded", effect_state="applied",
            receipt={"effect_state": "applied", "result_available": False, "downstream_confirmed": True},
            error={"code": "output_validation_error", "message": "The downstream effect was confirmed, but its response did not match declared outputs."},
        )

    @staticmethod
    def _check_deadlines(record: InvocationRecord) -> None:
        now = datetime.now(timezone.utc)
        if record.lease_expires_at is None or record.lease_expires_at <= now:
            raise OdaError("action_attempt_expired", "The execution attempt expired before dispatch")
        deadline = record.execution_expires_at or record.expires_at
        if deadline is None or deadline <= now:
            raise OdaError("action_expired", "The invocation expired before dispatch")


class HttpReconciler:
    """Read-only downstream reconciliation of already accepted HTTP attempts."""

    def __init__(
        self, engine: sa.Engine, store: InvocationStore, policy: ActionPolicy, *,
        resolve_current: Callable[[str, str, str], ResolvedAction], adapters: Mapping[str, HttpActionAdapter],
    ) -> None:
        if store.engine is not engine:
            raise OdaError("action_configuration_error", "HTTP reconciliation requires the ledger's database engine")
        self._engine, self._store, self._policy = engine, store, policy
        self._resolve_current, self._adapters = resolve_current, dict(adapters)

    def run_once(self, actor: ActionActor, *, now: datetime | None = None, limit: int = 100) -> dict[str, int]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise OdaError("validation_error", "Reconciliation limit must be between 1 and 1000")
        self._policy.require_reconcile(actor, "HTTP Action invocations")
        at = now or datetime.now(timezone.utc)
        with self._engine.begin() as conn:
            due = self._store.claim_due_http(conn, actor.tenant_id, now=at, limit=limit)
        reconciled = still_running = 0
        for record in due:
            self._policy.require_reconcile(actor, f"{record.concept}.{record.action_name}")
            adapter = self._adapters.get(f"{record.concept}.{record.action_name}")
            if adapter is None:
                still_running += 1
                continue
            try:
                resolved = self._resolve_current(actor.tenant_id, record.concept, record.action_name)
                outcome = adapter.reconcile(record, resolved)
            except Exception:
                still_running += 1
                continue
            if outcome is None or outcome.status == "running":
                still_running += 1
                continue
            settled = HttpActionExecutor.settle(
                self._engine, self._store, self._policy, record.actor, record, outcome, resolved=resolved,
            )
            reconciled += int(settled.status != "running")
        return {"reconciled": reconciled, "still_running": still_running}


def _parameters(record: InvocationRecord) -> dict[str, Any]:
    target = record.target_key or {}
    values: dict[str, Any] = {**record.args}
    if len(target) == 1:
        values["id"] = next(iter(target.values()))
    else:
        values["id"] = target
    values.update({f"key_{name}": value for name, value in target.items()})
    return values


def _request_body(template: str | None, values: Mapping[str, Any]) -> Any:
    if template is None:
        return dict(values)
    try:
        parsed = json.loads(template)
    except json.JSONDecodeError as exc:
        raise OdaError("action_configuration_error", "HTTP Action body_template must be valid JSON") from exc
    return _substitute(parsed, values)


def _substitute(value: Any, values: Mapping[str, Any]) -> Any:
    if isinstance(value, list):
        return [_substitute(item, values) for item in value]
    if isinstance(value, dict):
        return {key: _substitute(item, values) for key, item in value.items()}
    if isinstance(value, str) and value.startswith("$"):
        key = value[1:]
        if key not in values:
            raise OdaError("action_configuration_error", "HTTP Action body_template has an unresolved placeholder")
        return values[key]
    return value


def _bounded_body(response: httpx.Response, maximum: int) -> bytes | None:
    chunks: list[bytes] = []
    size = 0
    for chunk in response.iter_bytes():
        size += len(chunk)
        if size > maximum:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _error(code: str, *, applied: bool | None) -> dict[str, str]:
    if applied is True:
        message = "The downstream effect was confirmed."
    elif applied is False:
        message = "The downstream operation was rejected without application."
    else:
        message = "The downstream outcome could not be determined; it was not retried."
    return {"code": code, "message": message}
