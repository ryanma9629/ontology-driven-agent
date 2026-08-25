"""Relational A-Box backend.

This backend compiles the ODA DSL to SQLAlchemy Core relational queries and
executes them through SQLAlchemy engines. The current implementation is
validated against PostgreSQL while keeping PostgreSQL-specific behavior
isolated here.
"""

from .compiler import CompiledQuery, OutputColumn, TraversePlan, build_query, resolve_path
from .executor import ExecutedQuery, QueryExecutor

BACKEND_FAMILY = "relational"

__all__ = [
    "BACKEND_FAMILY",
    "CompiledQuery",
    "ExecutedQuery",
    "OutputColumn",
    "QueryExecutor",
    "TraversePlan",
    "build_query",
    "resolve_path",
]
