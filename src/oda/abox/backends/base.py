"""Backend adapter protocols for A-Box query execution."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional, Protocol

from ...tbox.model import TBox
from ..query.dsl import Query

if TYPE_CHECKING:
    from ...rules.evaluator import RuleBudget, RuleStepResult
    from ...rules.plan import RulePlan


class QueryCompiler(Protocol):
    """Compile a backend-neutral ODA query DSL for one storage family."""

    def compile(self, tbox: TBox, query: Query, *, include_refs: bool = False) -> Any:
        """Return a backend-specific compiled query object."""


class QueryExecutor(Protocol):
    """Execute a compiled query for one storage family."""

    def execute(self, compiled: Any, cursor: Optional[str] = None) -> Any:
        """Return a backend-specific executed result shaped as ODA rows."""


class RulePlanOptimizer(Protocol):
    """Optional backend capability for safely executing a RulePlan natively."""

    name: str

    def supports(self, plan: "RulePlan", *, include_evidence: bool) -> bool:
        """Return whether native execution preserves the requested Rule semantics."""

    def execute(self, plan: "RulePlan", budget: "RuleBudget") -> "RuleStepResult":
        """Execute a supported plan, failing closed when its budget is exceeded."""
