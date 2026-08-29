"""Relational physical-renderer extension point.

Validated Modeled SQL is currently rendered and executed by
``oda.abox.modeled_sql``.  This namespace remains for future relational
physical renderers without exposing an alternate semantic query runtime.
"""
BACKEND_FAMILY = "relational"

__all__ = ["BACKEND_FAMILY"]
