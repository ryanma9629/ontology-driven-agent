"""Backend-owned execution capability for physical ``effect: sql`` Actions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

import sqlalchemy as sa

from .contracts import ActionActor, ActionInspection, ActionIntent, InvocationRecord, ResolvedAction
from .inspection import inspect_sql
from .policy import ActionPolicy
from .sql import _PostgresSqlExecution
from .store import InvocationStore


class SqlActionProvider(Protocol):
    """Optional physical executor for T-Box Actions whose effect is SQL."""

    def inspect(self, resolved: ResolvedAction, intent: ActionIntent) -> ActionInspection:
        """Read the target state without applying a business mutation."""

    def execute(
        self,
        actor: ActionActor,
        claimed: InvocationRecord,
    ) -> InvocationRecord:
        """Apply one claimed Action atomically with the durable invocation store."""


class SqlActionProviderFactory(Protocol):
    """Build one fully configured SQL Action provider at composition time."""

    def __call__(
        self,
        engine: sa.Engine,
        *,
        store: InvocationStore,
        policy: ActionPolicy,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        statement_timeout_ms: int = 5000,
        lock_timeout_ms: int = 1000,
        max_affected_rows: int = 100,
        max_output_bytes: int = 1024 * 1024,
    ) -> SqlActionProvider:
        """Create a provider bound to one Action Invocation ledger."""


class PostgresSqlActionProvider:
    """Current PostgreSQL implementation of the SQL Action capability."""

    def __init__(
        self,
        engine: sa.Engine,
        *,
        store: InvocationStore,
        policy: ActionPolicy,
        resolve_current: Callable[[str, str, str], ResolvedAction],
        statement_timeout_ms: int = 5000,
        lock_timeout_ms: int = 1000,
        max_affected_rows: int = 100,
        max_output_bytes: int = 1024 * 1024,
    ) -> None:
        self._engine = engine
        self._store, self._policy = store, policy
        self._resolve_current = resolve_current
        self._statement_timeout_ms, self._lock_timeout_ms = statement_timeout_ms, lock_timeout_ms
        self._max_affected_rows, self._max_output_bytes = max_affected_rows, max_output_bytes

    def inspect(self, resolved: ResolvedAction, intent: ActionIntent) -> ActionInspection:
        return inspect_sql(self._engine, resolved, intent)

    def execute(
        self,
        actor: ActionActor,
        claimed: InvocationRecord,
    ) -> InvocationRecord:
        return _PostgresSqlExecution(
            self._engine,
            self._store,
            self._policy,
            resolve_current=self._resolve_current,
            statement_timeout_ms=self._statement_timeout_ms,
            lock_timeout_ms=self._lock_timeout_ms,
            max_affected_rows=self._max_affected_rows,
            max_output_bytes=self._max_output_bytes,
        ).run(actor, claimed)
