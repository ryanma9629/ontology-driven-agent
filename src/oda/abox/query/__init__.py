"""Backend-neutral query layer: DSL (SPEC §6) and errors (SPEC §8)."""

from .dsl import CompareSpec, OrderBy, Query, TraverseSpec
from .errors import QueryError

__all__ = [
    "CompareSpec",
    "OrderBy",
    "Query",
    "QueryError",
    "TraverseSpec",
]
