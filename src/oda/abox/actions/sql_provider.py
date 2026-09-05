"""Backend-owned execution capability for physical ``effect: sql`` Actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import sqlalchemy as sa

from .contracts import ActionActor, ActionInspection, ActionIntent, InvocationRecord, ResolvedAction
from .inspection import inspect_sql
from .policy import ActionPolicy
from .sql import SqlActionExecutor
from .store import InvocationStore


class SqlActionProvider(Protocol):
    """Optional physical executor for T-Box Actions whose effect is SQL."""

    def inspect(self, resolved: ResolvedAction, intent: ActionIntent) -> ActionInspection:
        """Read the target state without applying a business mutation."""

    def execute(
        self,
        actor: ActionActor,
        claimed: InvocationRecord,
        *,
        store: InvocationStore,
        policy: ActionPolicy,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        statement_timeout_ms: int = 5000,
        lock_timeout_ms: int = 1000,
        max_affected_rows: int = 100,
        max_output_bytes: int = 1024 * 1024,
    ) -> InvocationRecord:
        """Apply one claimed Action atomically with the durable invocation store."""


class PostgresSqlActionProvider:
    """Current PostgreSQL implementation of the SQL Action capability."""

    def __init__(self, engine: sa.Engine) -> None:
        self._engine = engine

    def inspect(self, resolved: ResolvedAction, intent: ActionIntent) -> ActionInspection:
        return inspect_sql(self._engine, resolved, intent)

    def execute(
        self,
        actor: ActionActor,
        claimed: InvocationRecord,
        *,
        store: InvocationStore,
        policy: ActionPolicy,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        statement_timeout_ms: int = 5000,
        lock_timeout_ms: int = 1000,
        max_affected_rows: int = 100,
        max_output_bytes: int = 1024 * 1024,
    ) -> InvocationRecord:
        return SqlActionExecutor(
            self._engine,
            store,
            policy,
            resolve_current=resolve_current,
            statement_timeout_ms=statement_timeout_ms,
            lock_timeout_ms=lock_timeout_ms,
            max_affected_rows=max_affected_rows,
            max_output_bytes=max_output_bytes,
        ).run(actor, claimed)
