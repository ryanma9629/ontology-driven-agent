"""Tests for the leveled verbose trace printer."""

from __future__ import annotations

import io

from ontoda.demo import TracePrinter


def _query_payload() -> dict:
    return {
        "dsl": {"select": "Invoice"},
        "sql": "SELECT invoice.total AS o0 FROM invoice",
        "sql_literal": "SELECT invoice.total AS o0 FROM invoice LIMIT 5",
        "rows": 2,
        "truncated": False,
        "items": [{"total": "1.23"}, {"total": "4.56"}],
    }


def test_level1_shows_sql_but_not_items() -> None:
    out = io.StringIO()
    TracePrinter(level=1, stream=out)("query", _query_payload())
    text = out.getvalue()
    assert "SELECT invoice.total" in text
    assert "1.23" not in text  # items not dumped at level 1


def test_level2_shows_items() -> None:
    out = io.StringIO()
    TracePrinter(level=2, stream=out)("query", _query_payload())
    assert "1.23" in out.getvalue()


def test_level3_shows_literal_sql() -> None:
    out = io.StringIO()
    TracePrinter(level=3, stream=out)("query", _query_payload())
    assert "LIMIT 5" in out.getvalue()


def test_new_tool_kinds_render_at_level1() -> None:
    out = io.StringIO()
    tp = TracePrinter(level=1, stream=out)
    tp("relate", {"a": "Customer", "b": "Genre", "paths": 1})
    tp("sample", {"concept": "Customer", "rows": 3})
    tp("property_values", {"concept": "Genre", "property": "name", "values_count": 25})
    text = out.getvalue()
    assert "relate" in text and "Customer" in text
    assert "sample" in text
    assert "property_values" in text


def test_chat_request_summary_at_level2() -> None:
    out = io.StringIO()
    TracePrinter(level=2, stream=out)(
        "chat_request", {"message_count": 3, "estimated_tokens": 120}
    )
    assert "3" in out.getvalue() and "120" in out.getvalue()
