"""Recall-layer errors with SPEC §8 error codes."""

from __future__ import annotations

from ..errors import OntodaError


class RecallError(OntodaError):
    """A recall failure.

    ``code`` is a machine-readable SPEC §8 error code — for this layer:
    ``validation_error`` or ``not_found``.
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(code, message)
