"""Trusted, bounded recovery of abandoned atomic PostgreSQL attempts."""

from datetime import datetime, timezone

import sqlalchemy as sa

from ...errors import OdaError
from .binding import utc
from .contracts import ActionActor
from .policy import ActionPolicy
from .store import InvocationStore


class ActionReconciler:
    """A locked SQL attempt proves that business commit did not succeed.

    Active transactions hold the same row lock and are skipped. No recovery
    path dispatches SQL, renews a claim, or automatically retries a mutation.
    HTTP/legacy records are deliberately not eligible for this provider.
    """

    def __init__(self, engine: sa.Engine, store: InvocationStore, policy: ActionPolicy) -> None:
        if engine.dialect.name != "postgresql" or store.engine is not engine:
            raise OdaError("action_configuration_error", "SQL recovery requires the ledger's PostgreSQL engine")
        self._engine, self._store, self._policy = engine, store, policy

    def run_once(
        self, actor: ActionActor, *, now: datetime | None = None, limit: int = 100,
    ) -> dict[str, int]:
        self._policy.require_reconcile(actor, "SQL Action invocations")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise OdaError("validation_error", "Recovery limit must be between 1 and 1000")
        cutoff = utc(now or datetime.now(timezone.utc))
        with self._engine.connect().execution_options(isolation_level="READ COMMITTED") as conn:
            with conn.begin():
                conn.exec_driver_sql("SET LOCAL statement_timeout = '5000ms'")
                conn.exec_driver_sql("SET LOCAL lock_timeout = '1000ms'")
                records = self._store.lock_due_sql(conn, actor.tenant_id, now=cutoff, limit=limit)
                for record in records:
                    self._policy.require_reconcile(actor, f"{record.concept}.{record.action_name}")
                    self._store.finish(
                        conn, record, status="failed", effect_state="not_applied", now=cutoff,
                        error={"code": "action_attempt_abandoned",
                               "message": "The SQL attempt ended without a committed effect or receipt. It was not retried."},
                    )
        return {"recovered": len(records)}
