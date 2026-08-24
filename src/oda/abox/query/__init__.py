"""Query layer: DSL (SPEC §6), errors (SPEC §8), and SQL rewrite."""

from .dsl import OrderBy, Query, TraverseSpec
from .errors import QueryError
from .rewrite import CompiledQuery, OutputColumn, build_query

__all__ = [
    "CompiledQuery",
    "OrderBy",
    "OutputColumn",
    "Query",
    "QueryError",
    "TraverseSpec",
    "build_query",
]
