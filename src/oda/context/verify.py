"""Claim verification (SPEC §7: the ``verify`` tool).

Checks an agent's asserted value against the semantics layer's own
re-execution of the query it claims to be based on. Pure comparison logic;
the service executes the query independently.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

Op = Literal["=", "!=", ">", "<", ">=", "<=", "\u2248"]  # ≈


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str  # result key to check (aggregate alias or projected field)
    op: Op
    value: Any
    tolerance: Optional[float] = None  # for "=" / "≈" numeric comparisons
    where: Optional[dict[str, Any]] = None  # anchor to a specific row (Q2-C)


def compare(actual: Any, op: str, value: Any, tolerance: Optional[float]) -> tuple[str, Optional[float]]:
    """Return (verdict, diff). Verdict is true | false | unverifiable."""
    numeric_actual = isinstance(actual, (int, float, Decimal)) and not isinstance(actual, bool)
    numeric_value = isinstance(value, (int, float)) and not isinstance(value, bool)

    if numeric_actual and numeric_value:
        a = float(actual)
        v = float(value)
        diff = a - v
        tol = tolerance if tolerance is not None else 0.0
        if op in ("=", "\u2248"):
            return ("true" if abs(diff) <= tol else "false"), diff
        if op == "!=":
            return ("true" if abs(diff) > tol else "false"), diff
        if op == ">":
            return ("true" if a > v else "false"), diff
        if op == "<":
            return ("true" if a < v else "false"), diff
        if op == ">=":
            return ("true" if a >= v else "false"), diff
        if op == "<=":
            return ("true" if a <= v else "false"), diff

    # non-numeric or mixed types: only equality/inequality is meaningful
    if op == "=":
        return ("true" if actual == value else "false"), None
    if op == "!=":
        return ("true" if actual != value else "false"), None
    return "unverifiable", None
