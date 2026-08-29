"""A-Box physical-renderer extension points.

``oda.abox.modeled_sql`` is Oda's sole read-query compiler and executor.
Backend packages reserve names for future physical renderers of validated
Modeled SQL against storage families with compatible query models.
"""

__all__ = ["document", "graph", "relational"]
