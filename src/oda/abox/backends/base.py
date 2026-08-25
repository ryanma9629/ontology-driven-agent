"""Backend adapter protocols for A-Box query execution."""

from __future__ import annotations

from typing import Any, Optional, Protocol

from ...tbox.model import TBox
from ..query.dsl import Query


class QueryCompiler(Protocol):
    """Compile a backend-neutral ODA query DSL for one storage family."""

    def compile(self, tbox: TBox, query: Query, *, include_refs: bool = False) -> Any:
        """Return a backend-specific compiled query object."""


class QueryExecutor(Protocol):
    """Execute a compiled query for one storage family."""

    def execute(self, compiled: Any, cursor: Optional[str] = None) -> Any:
        """Return a backend-specific executed result shaped as ODA rows."""
