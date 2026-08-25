"""Lightweight in-process metrics (SPEC §13: per-tool observability).

Counters and summaries, rendered in Prometheus text format by
``render``. No external dependencies; dashboards are out of scope for v1.
"""

from __future__ import annotations

import threading
from typing import Optional

_default_metrics: Optional["Metrics"] = None
_FORBIDDEN_LABEL_NAMES = frozenset(
    {
        "api_key",
        "concept",
        "dsl",
        "object_id",
        "query",
        "request_id",
        "rule",
        "row_key",
        "sql",
        "tenant",
        "tenant_id",
        "value",
    }
)


class Metrics:
    def __init__(self) -> None:
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._summaries: dict[tuple[str, tuple[tuple[str, str], ...]], tuple[float, float]] = {}
        self._lock = threading.Lock()  # parallel tool calls mutate counters

    def _labels(self, labels: dict) -> tuple[tuple[str, str], ...]:
        forbidden = sorted(set(labels) & _FORBIDDEN_LABEL_NAMES)
        if forbidden:
            raise ValueError(f"sensitive Prometheus label names are forbidden: {', '.join(forbidden)}")
        return tuple(sorted(labels.items()))

    def inc(self, name: str, value: float = 1.0, **labels) -> None:
        key = (name, self._labels(labels))
        with self._lock:
            self._counters[key] = self._counters.get(key, 0.0) + value

    def observe(self, name: str, value: float, **labels) -> None:
        key = (name, self._labels(labels))
        with self._lock:
            total, count = self._summaries.get(key, (0.0, 0.0))
            self._summaries[key] = (total + value, count + 1)

    def render(self) -> str:
        with self._lock:
            counter_items = list(self._counters.items())
            summary_items = list(self._summaries.items())
        lines: list[str] = []
        for (name, labels), value in sorted(counter_items):
            lines.append(f"{name}{_fmt(labels)} {value:g}")
        for (name, labels), (total, count) in sorted(summary_items):
            lines.append(f"{name}_sum{_fmt(labels)} {total:g}")
            lines.append(f"{name}_count{_fmt(labels)} {count:g}")
        return "\n".join(lines) + ("\n" if lines else "")


def _fmt(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{v}"' for k, v in labels) + "}"


def get_metrics() -> Metrics:
    """The process-wide default metrics registry (used by the guard)."""
    global _default_metrics
    if _default_metrics is None:
        _default_metrics = Metrics()
    return _default_metrics


def reset_metrics() -> None:
    """Drop the process-wide default registry (test isolation)."""
    global _default_metrics
    _default_metrics = None
