"""Answer self-check: verify numeric claims in the agent's answer against the
rows returned by the queries it performed (post-hoc grounding).

Conservative by design: only numbers that carry a field hint matching a
numeric result field are judged; everything else is ``unverifiable`` so we
never flag a contradiction we cannot prove.
"""

from __future__ import annotations

import re
from typing import Optional

_NUMBER_RE = re.compile(r"(?<![A-Za-z0-9_])(\$?\s?\d[\d,]*(?:\.\d+)?)")

# Tokens that strongly suggest a numeric metric field, so a shared token
# between the answer's context and a result field means the same metric
# (avoids e.g. "album" matching an unrelated ``album_id`` column).
_STRONG_HINT = frozenset(
    {
        "total", "sold", "count", "sum", "avg", "average", "price", "cost",
        "amount", "value", "spend", "spent", "revenue", "quantity",
        "units", "tracks", "albums", "customers", "invoices", "rows",
    }
)

_STATUS_ORDER = {"contradicted": 0, "verified": 1, "unverifiable": 2}


def extract_facts(answer: str) -> list[tuple[str, float]]:
    """Pull (field_hint, value) pairs from the answer text.

    The hint is the up-to-3 words before and 2 after the number, used to
    match the numeric field it refers to (e.g. "23,456 total" hints "total").
    """
    facts: list[tuple[str, float]] = []
    for match in _NUMBER_RE.finditer(answer):
        raw = match.group(1).replace("$", "").replace(",", "").strip()
        try:
            value = float(raw)
        except ValueError:
            continue
        before = answer[max(0, match.start() - 40): match.start()]
        after = answer[match.end(): match.end() + 24]
        words = re.findall(r"[A-Za-z_]+", before)[-3:]
        words += re.findall(r"[A-Za-z_]+", after)[:2]
        facts.append((" ".join(words), value))
    return facts


def _numeric_fields(items: list[dict]) -> list[tuple[str, float]]:
    """Numeric result fields, tolerating string-encoded numbers (Decimal
    values serialize to strings through the tool-message JSON bridge)."""
    fields: list[tuple[str, float]] = []
    for item in items:
        for key, value in item.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                fields.append((key, float(value)))
            elif isinstance(value, str):
                try:
                    fields.append((key, float(value)))
                except ValueError:
                    pass
    return fields


def _match_field(
    hint_words: set[str], numeric_fields: list[tuple[str, float]]
) -> Optional[tuple[str, float]]:
    """The numeric field whose key shares a strong token with the hint."""
    for key, field_value in numeric_fields:
        key_words = set(re.split(r"[._\s]", key.lower()))
        if key_words & hint_words and key_words & _STRONG_HINT:
            return key, field_value
    return None


def check_answer(answer: str, items: list[dict]) -> list[dict]:
    """Judge each numeric fact in the answer against query result rows.

    Returns a list of ``{value, hint, status, evidence}`` where status is
    ``verified`` / ``contradicted`` / ``unverifiable``. Empty when there are
    no rows to check against.
    """
    if not items:
        return []
    numeric_fields = _numeric_fields(items)
    checks: list[dict] = []
    for hint, value in extract_facts(answer):
        matched = None
        if hint:
            matched = _match_field(set(hint.lower().split()), numeric_fields)
        if matched is None:
            checks.append(
                {"value": value, "hint": hint, "status": "unverifiable", "evidence": None}
            )
            continue
        key, field_value = matched
        if abs(field_value - value) <= max(0.01, abs(field_value) * 0.01):
            checks.append(
                {"value": value, "hint": hint, "status": "verified", "evidence": key}
            )
        else:
            checks.append(
                {"value": value, "hint": hint, "status": "contradicted", "evidence": key}
            )
    checks.sort(key=lambda c: _STATUS_ORDER[c["status"]])
    return checks
