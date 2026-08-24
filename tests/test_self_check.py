"""Tests for the answer self-checker (post-hoc numeric grounding)."""

from __future__ import annotations

from oda.agent.self_check import check_answer, extract_facts


def test_verified_when_value_matches_row() -> None:
    items = [{"track.album.title": "Minha Historia", "total_sold": 27}]
    checks = check_answer("The top album, Minha Historia, sold 27 units.", items)
    assert any(c["status"] == "verified" and c["value"] == 27 for c in checks)


def test_contradicted_when_value_differs() -> None:
    items = [{"total_sold": 27}]
    checks = check_answer("The top album sold 25 units.", items)
    assert any(c["status"] == "contradicted" for c in checks)


def test_unverifiable_without_matching_field() -> None:
    items = [{"total_sold": 27}]
    checks = check_answer("The album was released in 1991.", items)
    assert checks and all(c["status"] == "unverifiable" for c in checks)


def test_currency_verified() -> None:
    items = [{"total": 3.96}]
    checks = check_answer("The invoice total was $3.96.", items)
    assert any(c["status"] == "verified" and c["value"] == 3.96 for c in checks)


def test_album_id_does_not_cross_match() -> None:
    """A shared 'album' token must not match an unrelated numeric album_id."""
    items = [{"track.album.title": "X", "album_id": 5, "total_sold": 27}]
    checks = check_answer("Minha Historia sold 27 units.", items)
    assert any(c["status"] == "verified" for c in checks)
    assert not any(c["status"] == "contradicted" for c in checks)


def test_no_items_returns_empty() -> None:
    assert check_answer("anything 42", []) == []


def test_extract_facts_skips_dates_and_ids() -> None:
    """Bare numbers without a field context stay unverifiable, not wrong."""
    items = [{"total_sold": 27}]
    checks = check_answer("There were 12 genres and 3456 tracks.", items)
    assert all(c["status"] == "unverifiable" for c in checks)


def test_thousand_separator() -> None:
    items = [{"total": 23456.0}]
    checks = check_answer("Sales reached 23,456 total.", items)
    assert any(c["status"] == "verified" for c in checks)
