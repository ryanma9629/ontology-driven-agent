"""Contracts for physical A-Box query backends.

Modeled SQL remains the sole semantic language.  A backend receives only a
validated query and its semantic catalog, then owns physical compilation and
bounded execution for one storage family.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Protocol, runtime_checkable

from ..modeled_sql.catalog import SemanticCatalog
from ..modeled_sql.execute import ExecutedModeledQuery
from ..modeled_sql.validate import ValidatedModeledQuery
from ...runtime.config import QueryConfig


@dataclass(frozen=True)
class CompiledABoxQuery:
    """Opaque backend compilation result with the public execution budget."""

    effective_limit: int


class ABoxBackend(Protocol):
    """Compile and execute validated Modeled SQL for one physical A-Box."""

    name: str
    dialect: str

    def compile(
        self,
        validated: ValidatedModeledQuery,
        catalog: SemanticCatalog,
    ) -> CompiledABoxQuery:
        """Compile one semantic query without database I/O."""

    def execute(
        self,
        compiled: CompiledABoxQuery,
        parameters: Mapping[str, object],
        query_config: QueryConfig,
    ) -> ExecutedModeledQuery:
        """Execute one bounded physical query."""


@runtime_checkable
class ABoxQueryDiagnostics(Protocol):
    """Optional trusted diagnostics for a query backend.

    Physical SQL is useful for an operator trace, but it is not part of the
    semantic query contract: document or graph backends need not expose it.
    """

    def diagnostic_sql(self, compiled: CompiledABoxQuery) -> str | None:
        """Return trusted backend diagnostics, never user-facing query data."""


@runtime_checkable
class ABoxSchemaIntrospection(Protocol):
    """Optional physical-schema inspection capability for an A-Box."""

    def profile_schema(self, **options: object) -> dict:
        """Return the backend's physical schema profile for trusted operators."""
