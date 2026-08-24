"""SPEC §8 response envelope shared by the REST and MCP transports.

Every tool returns ``{"ok": true, "data": ...}`` on success and
``{"ok": false, "error": {"code", "message", "hint?}}`` on failure.
Database errors are sanitized so raw SQL, schema, or connection strings
never leak to the agent.
"""

from __future__ import annotations

import functools
import logging
from typing import Any, Callable

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from ...errors import OdaError, repair_hint

logger = logging.getLogger(__name__)

# PostgreSQL SQLSTATEs that map to specific SPEC §8 codes:
# 42P01 undefined_table, 42703 undefined_column -> schema_drift
# 57014 query_canceled (statement_timeout)       -> timeout
_DRIFT_SQLSTATES = {"42P01", "42703"}
_TIMEOUT_SQLSTATES = {"57014"}


def _sqlstate(exc: SQLAlchemyError) -> str | None:
    orig = getattr(exc, "orig", None)
    if orig is not None:
        state = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if state:
            return str(state)
    return None


def ok(data: Any) -> dict:
    return {"ok": True, "data": data}


def err(code: str, message: str, hint: str | None = None, details: dict | None = None) -> dict:
    payload = {"code": code, "message": message}
    if hint:
        payload["hint"] = hint
    if details:
        payload["details"] = details
    return {"ok": False, "error": payload}


def guard(fn: Callable, metrics: Any = None) -> Callable:
    """Wrap a tool handler so any failure becomes a SPEC §8 error envelope.

    Also records per-tool metrics (SPEC §13): call counts by outcome,
    latency summaries, and error counts by code.
    """
    import time

    if metrics is None:
        from ...runtime.metrics import get_metrics

        metrics = get_metrics()

    @functools.wraps(fn)
    def wrapped(*args: Any, **kwargs: Any) -> dict:
        import time

        from ...runtime.tracing import get_tracer

        start = time.perf_counter()
        tool = fn.__name__
        request = kwargs.get("request")
        if request is None:
            request = next((arg for arg in args if hasattr(arg, "state")), None)
        request_id = getattr(getattr(request, "state", None), "request_id", None)
        with get_tracer().start_as_current_span(f"tool:{tool}") as span:
            span.set_attribute("tool", tool)
            span.set_attribute("oda.tool", tool)
            if request_id is not None:
                span.set_attribute("oda.request_id", request_id)
            try:
                result = ok(fn(*args, **kwargs))
                metrics.inc("oda_tool_calls_total", tool=tool, ok="true")
                span.set_attribute("ok", "true")
                span.set_attribute("oda.ok", True)
                return result
            except OdaError as exc:
                metrics.inc("oda_tool_calls_total", tool=tool, ok="false")
                metrics.inc("oda_errors_total", tool=tool, code=exc.code)
                if exc.code == "query_too_expensive" and exc.details and exc.details.get("budget"):
                    metrics.inc(
                        "oda_query_budget_rejections_total", budget=exc.details["budget"]
                    )
                span.set_attribute("ok", "false")
                span.set_attribute("code", exc.code)
                span.set_attribute("oda.ok", False)
                span.set_attribute("oda.error_code", exc.code)
                hint = exc.hint or repair_hint(tool, exc.code, exc.message)
                return err(exc.code, exc.message, hint, exc.details)
            except ValidationError as exc:
                metrics.inc("oda_tool_calls_total", tool=tool, ok="false")
                metrics.inc("oda_errors_total", tool=tool, code="validation_error")
                span.set_attribute("ok", "false")
                span.set_attribute("code", "validation_error")
                span.set_attribute("oda.ok", False)
                span.set_attribute("oda.error_code", "validation_error")
                details = [
                    f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
                    for e in exc.errors()
                ]
                message = "; ".join(details)
                return err(
                    "validation_error",
                    message,
                    repair_hint(tool, "validation_error", message),
                )
            except SQLAlchemyError as exc:
                logger.exception("database error during tool call")
                metrics.inc("oda_tool_calls_total", tool=tool, ok="false")
                span.set_attribute("ok", "false")
                state = _sqlstate(exc)
                if state in _DRIFT_SQLSTATES:
                    metrics.inc("oda_errors_total", tool=tool, code="schema_drift")
                    span.set_attribute("code", "schema_drift")
                    span.set_attribute("oda.ok", False)
                    span.set_attribute("oda.error_code", "schema_drift")
                    return err(
                        "schema_drift",
                        "the T-Box mapping no longer matches the database schema",
                        hint="run `oda drift-check` to list the broken mappings",
                    )
                if state in _TIMEOUT_SQLSTATES:
                    metrics.inc("oda_errors_total", tool=tool, code="timeout")
                    span.set_attribute("code", "timeout")
                    span.set_attribute("oda.ok", False)
                    span.set_attribute("oda.error_code", "timeout")
                    return err(
                        "timeout",
                        "the statement exceeded its time limit",
                        hint="narrow the query with more specific filters",
                    )
                metrics.inc("oda_errors_total", tool=tool, code="db_error")
                span.set_attribute("code", "db_error")
                span.set_attribute("oda.ok", False)
                span.set_attribute("oda.error_code", "db_error")
                return err(
                    "db_error",
                    "database error; check the T-Box mapping or database state",
                    hint="a schema_drift or bad mapping usually surfaces here",
                )
            except Exception:
                logger.exception("internal error during tool call")
                metrics.inc("oda_tool_calls_total", tool=tool, ok="false")
                metrics.inc("oda_errors_total", tool=tool, code="internal_error")
                span.set_attribute("ok", "false")
                span.set_attribute("code", "internal_error")
                span.set_attribute("oda.ok", False)
                span.set_attribute("oda.error_code", "internal_error")
                return err("internal_error", "internal error")
            finally:
                metrics.observe(
                    "oda_tool_latency_seconds", time.perf_counter() - start, tool=tool
                )
                span.set_attribute(
                    "latency_ms", round((time.perf_counter() - start) * 1000, 2)
                )

    return wrapped
