"""Attempt-fenced PostgreSQL execution with atomic business effects and receipts."""

from collections.abc import Callable
from datetime import date, datetime, time, timezone
import json
from uuid import UUID

import sqlalchemy as sa

from ...errors import OdaError
from .binding import has_valid_approval_binding
from .contracts import ActionActor, InvocationRecord, InvokeActionRequest, ResolvedAction
from .inspection import inspect_sql
from .policy import ActionPolicy
from .sql_guard import validate_action_sql
from .store import InvocationStore
from .validation import inspection_fingerprint, request_fingerprint, validate_intent, validate_outputs


class _PostgresSqlExecution:
    """Provider-private PostgreSQL execution for one previously claimed invocation."""

    def __init__(
        self, engine: sa.Engine, store: InvocationStore, policy: ActionPolicy, *,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        statement_timeout_ms: int = 5000, lock_timeout_ms: int = 1000,
        max_affected_rows: int = 100, max_output_bytes: int = 1024 * 1024,
    ) -> None:
        if engine.dialect.name != "postgresql" or store.engine is not engine:
            raise OdaError("action_configuration_error", "Atomic SQL execution requires the ledger's PostgreSQL engine")
        if min(statement_timeout_ms, lock_timeout_ms, max_affected_rows, max_output_bytes) < 1:
            raise ValueError("Action execution limits must be positive")
        self._engine, self._store, self._policy = engine, store, policy
        self._resolve_current = resolve_current
        self._statement_timeout_ms, self._lock_timeout_ms = statement_timeout_ms, lock_timeout_ms
        self._max_affected_rows, self._max_output_bytes = max_affected_rows, max_output_bytes

    def run(self, actor: ActionActor, claimed_record: InvocationRecord) -> InvocationRecord:
        saved = self._store.get(actor, claimed_record.invocation_id)
        if saved.status != "running":
            self._policy.require(actor, f"{saved.concept}.{saved.action_name}", "execute")
            return saved
        if saved.provider_kind != "sql":
            raise OdaError("action_configuration_error", "This invocation does not belong to the SQL provider")
        if claimed_record.attempt_token is None or claimed_record.attempt_token != saved.attempt_token:
            raise OdaError("conflict", "Action execution attempt does not own this invocation")
        try:
            with self._engine.connect().execution_options(isolation_level="SERIALIZABLE") as conn:
                with conn.begin():
                    self._limits(conn)
                    record = self._store.lock_invocation(conn, actor, saved.invocation_id)
                    if record.status != "running" or record.attempt_token != saved.attempt_token:
                        return record
                    receipt = self._execute(conn, actor, record)
                    finished = self._store.finish(
                        conn, record, status="succeeded", effect_state=receipt["effect_state"], receipt=receipt,
                    )
                return finished
        except Exception as exc:
            # The transaction context has rolled back/closed before settlement.
            # Even an exception while COMMIT is acknowledged is NOT evidence of
            # rollback. The separately locked authoritative ledger decides.
            return self._settle(actor, saved, _safe_error(exc))

    def _execute(self, conn: sa.Connection, actor: ActionActor, record: InvocationRecord) -> dict:
        self._policy.require(actor, f"{record.concept}.{record.action_name}", "execute")
        resolved = self._resolve_current(actor.tenant_id, record.concept, record.action_name)
        if resolved is None or (resolved.concept, resolved.action_name, resolved.schema_ver, resolved.execution_ver) != (
            record.concept, record.action_name, record.schema_ver, record.execution_ver,
        ):
            raise OdaError("schema_drift", "The Action definition has changed")
        sql = resolved.action.sql
        if record.provider_kind != "sql" or resolved.action.effect != "sql" or sql is None:
            raise OdaError("action_configuration_error", "The invocation has no current SQL execution binding")
        _check_deadlines(record)
        if sql.write:
            if not has_valid_approval_binding(record):
                raise OdaError("conflict", "The frozen approval binding is invalid")
            if record.reviewed_by is None and not self._policy.is_preauthorized(actor, resolved.action_id):
                raise OdaError("permission_denied", "The Action requires approval or current preauthorization")
        intent = validate_intent(actor, InvokeActionRequest(
            mode="execute", concept=record.concept, action=record.action_name, key=record.target_key,
            args=record.args, idempotency_key=record.idempotency_key, expected_schema_ver=record.schema_ver,
        ), resolved)
        if request_fingerprint(intent) != record.request_fingerprint:
            raise OdaError("conflict", "The frozen Action intent no longer matches its binding")
        statement = sql.statement or sql.procedure or ""
        validate_action_sql(statement, write=sql.write, procedure=sql.procedure is not None)
        if sql.write:
            inspection = inspect_sql(self._engine, resolved, intent, connection=conn)
            if not inspection.allowed:
                raise OdaError("action_precondition_failed", "The Action is no longer allowed for this target")
            if inspection_fingerprint(inspection) != record.inspection_fingerprint:
                raise OdaError("action_state_changed", "Relevant Action state has changed since preparation")
            _check_deadlines(record)
            result = conn.execute(sa.text(statement), _parameters(intent))
            return self._receipt(result, resolved)

        # A read-only transaction cannot lock/update the durable ledger. Hold
        # its attempt lock on conn while a separate, database-enforced read-only
        # transaction performs the query. No business effect needs atomic commit.
        with self._engine.connect().execution_options(isolation_level="SERIALIZABLE") as reader:
            with reader.begin():
                reader.exec_driver_sql("SET TRANSACTION READ ONLY")
                self._limits(reader)
                _check_deadlines(record)
                result = reader.execute(sa.text(statement).execution_options(stream_results=True), _parameters(intent))
                return self._receipt(result, resolved)

    def _receipt(self, result, resolved: ResolvedAction) -> dict:
        sql = resolved.action.sql
        try:
            rows = result.mappings().fetchmany(2) if result.returns_rows else []
            if len(rows) > 1:
                raise OdaError("output_validation_error", "Action output must be at most one object")
            output = dict(rows[0]) if rows else {}
            affected = result.rowcount if sql.write else 0
            if sql.procedure is not None and sql.write:
                affected = output.pop("_oda_affected_rows", None)
            if sql.write and (type(affected) is not int or affected < 0
                              or affected > min(sql.max_affected_rows, self._max_affected_rows)):
                raise OdaError("action_effect_budget_exceeded", "Action affected-row count is unavailable or exceeds its budget")
            try:
                validated = validate_outputs(resolved, _wire_outputs(resolved, output)) if resolved.action.outputs else None
            except OdaError:
                raise OdaError("output_validation_error", "Action result does not match its declared outputs") from None
            receipt = {
                "effect_state": "applied" if sql.write else "not_applied", "affected_rows": affected,
                "result": validated, "result_available": validated is not None,
            }
            if len(json.dumps(receipt, ensure_ascii=False, allow_nan=False).encode("utf-8")) > self._max_output_bytes:
                raise OdaError("action_output_budget_exceeded", "Action receipt exceeds its output budget")
            return receipt
        finally:
            result.close()

    def _limits(self, conn: sa.Connection) -> None:
        conn.execute(sa.text("SELECT set_config('statement_timeout', :value, true)"), {"value": str(self._statement_timeout_ms)})
        conn.execute(sa.text("SELECT set_config('lock_timeout', :value, true)"), {"value": str(self._lock_timeout_ms)})

    def _settle(self, actor: ActionActor, attempted: InvocationRecord, error: dict) -> InvocationRecord:
        try:
            with self._engine.connect().execution_options(isolation_level="READ COMMITTED") as conn:
                with conn.begin():
                    self._limits(conn)
                    current = self._store.lock_invocation(conn, actor, attempted.invocation_id)
                    if current.provider_kind != "sql":
                        raise OdaError("action_configuration_error", "SQL settlement cannot resolve another provider")
                    if current.status != "running" or current.attempt_token != attempted.attempt_token:
                        return current
                    # If we acquired this lock and the same attempt is still
                    # running, no atomic SQL success/effect transaction committed.
                    return self._store.finish(conn, current, status="failed", effect_state="not_applied", error=error)
        except Exception:
            raise OdaError(
                "action_outcome_unknown", "The Action outcome could not be confirmed; inspect this invocation before any new execution",
                details={"invocation_id": str(attempted.invocation_id)},
            ) from None


def _parameters(intent) -> dict:
    return {**intent.bound_parameters, "_oda_tenant_id": intent.actor.tenant_id,
            "_oda_principal_id": intent.actor.principal_id}


def _check_deadlines(record: InvocationRecord) -> None:
    now = datetime.now(timezone.utc)
    if record.lease_expires_at is None or record.lease_expires_at <= now:
        raise OdaError("action_attempt_expired", "The execution attempt expired before dispatch")
    deadline = record.execution_expires_at or record.expires_at
    if deadline is None or deadline <= now:
        raise OdaError("action_expired", "The invocation expired before dispatch")


def _wire_outputs(resolved: ResolvedAction, output: dict) -> dict:
    """Normalize PG driver scalars only for their declared output type."""
    normalized = dict(output)
    native_types = {"date": date, "datetime": datetime, "time": time, "uuid": UUID}
    for name, definition in resolved.action.outputs.items():
        value = normalized.get(name)
        native = native_types.get(definition.type)
        if native is not None and type(value) is native:
            normalized[name] = str(value) if native is UUID else value.isoformat()
    return normalized


def _safe_error(exc: Exception) -> dict:
    # Never persist driver exception text, SQL, private state, or raw results.
    allowed = {
        "permission_denied", "schema_drift", "action_configuration_error", "conflict", "validation_error",
        "action_attempt_expired", "action_expired", "action_precondition_failed", "action_state_changed",
        "output_validation_error", "action_effect_budget_exceeded", "action_output_budget_exceeded",
    }
    code = exc.code if isinstance(exc, OdaError) and exc.code in allowed else "action_execution_failed"
    return {"code": code, "message": "The Action was not applied. A new invocation is required after addressing the failure."}
