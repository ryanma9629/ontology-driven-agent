"""In-process, per-tenant admission control for Oda transport tool calls."""

from __future__ import annotations

import math
import threading
import time
from contextlib import AbstractContextManager
from typing import Callable, Optional

from ..errors import OdaError
from ..runtime.config import RateLimitConfig
from ..runtime.metrics import get_metrics


_QUERY_TOOLS = {"query_abox"}
_ACTION_TOOLS = {"invoke_action"}


class _Admission(AbstractContextManager[None]):
    def __init__(self, controller: "AdmissionController", semaphores: list[threading.BoundedSemaphore]) -> None:
        self._controller = controller
        self._semaphores = semaphores

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type, exc_value, traceback) -> Optional[bool]:
        for semaphore in reversed(self._semaphores):
            semaphore.release()
        return None


class AdmissionController:
    """Token bucket plus non-blocking concurrency gates.

    Controllers are deliberately local to a service instance. They protect a
    tenant's pool and database even when no distributed rate-limit backend is
    configured. A later Redis-backed implementation can preserve this API.
    """

    def __init__(
        self,
        config: RateLimitConfig,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self._tokens = float(config.burst)
        self._last_refill = time_fn()
        self._requests = threading.BoundedSemaphore(config.max_concurrent_requests)
        self._queries = threading.BoundedSemaphore(config.max_concurrent_queries)
        self._actions = threading.BoundedSemaphore(config.max_concurrent_actions)

    def admit(self, tool: str, *, mode: str | None = None) -> AbstractContextManager[None]:
        if not self._config.enabled:
            return _Admission(self, [])

        self._take_token(tool)
        semaphores = [self._requests]
        if not self._requests.acquire(blocking=False):
            self._reject(tool, "concurrent_requests", retry_after_seconds=1)

        category: Optional[threading.BoundedSemaphore] = None
        reason = ""
        if tool in _QUERY_TOOLS:
            category, reason = self._queries, "concurrent_queries"
        elif tool in _ACTION_TOOLS and mode != "status":
            category, reason = self._actions, "concurrent_actions"
        if category is not None:
            if not category.acquire(blocking=False):
                self._requests.release()
                self._reject(tool, reason, retry_after_seconds=1)
            semaphores.append(category)
        return _Admission(self, semaphores)

    def _take_token(self, tool: str) -> None:
        with self._lock:
            now = self._time_fn()
            elapsed = max(0.0, now - self._last_refill)
            self._tokens = min(
                float(self._config.burst),
                self._tokens + elapsed * self._config.requests_per_minute / 60,
            )
            self._last_refill = now
            if self._tokens >= 1:
                self._tokens -= 1
                return
            wait = (1 - self._tokens) * 60 / self._config.requests_per_minute
        self._reject(tool, "requests_per_minute", retry_after_seconds=max(1, math.ceil(wait)))

    @staticmethod
    def _reject(tool: str, reason: str, retry_after_seconds: Optional[int] = None) -> None:
        details = {"reason": reason}
        if retry_after_seconds is not None:
            details["retry_after_seconds"] = retry_after_seconds
        get_metrics().inc("oda_rate_limited_total", tool=tool, reason=reason)
        raise OdaError(
            "rate_limited",
            "tool request was rejected by the service admission limit",
            hint="retry after the requested delay or narrow parallel tool use",
            details=details,
        )
