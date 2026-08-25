"""Shared Rule result identity types."""

from __future__ import annotations

from typing import Any

SubjectKey = tuple[tuple[str, Any], ...]

__all__ = ["SubjectKey"]
