"""Query-layer errors with SPEC §8 error codes."""

from __future__ import annotations

from ..errors import OntodaError


class QueryError(OntodaError):
    """A query that failed validation or planning.

    ``code`` is a machine-readable SPEC §8 error code — for this layer:
    ``validation_error``, ``unknown_concept``, or ``query_too_expensive``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)
