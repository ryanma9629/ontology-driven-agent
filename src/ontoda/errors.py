"""Shared domain error carrying a SPEC §8 machine-readable code."""

from __future__ import annotations


class OntodaError(Exception):
    """Base error for the ontology service.

    ``code`` is a machine-readable SPEC §8 error code; ``hint`` optionally
    tells the agent how to fix or route around the problem; ``details``
    carries structured extras (e.g. an approval id).
    """

    def __init__(
        self,
        code: str,
        message: str,
        hint: str | None = None,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details
