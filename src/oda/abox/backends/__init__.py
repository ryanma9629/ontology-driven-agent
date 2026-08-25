"""A-Box backend adapters.

The query DSL is backend-neutral. Backend packages compile or execute that DSL
against storage families with similar query models.
"""

__all__ = ["document", "graph", "relational"]
