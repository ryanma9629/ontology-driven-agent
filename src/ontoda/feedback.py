"""Recall feedback loop (SPEC §13): capture thumbs up/down, suggest aliases.

Thumbs-down feedback on a query/concept pair is the signal that the exact
match vocabulary is missing a term: the query words are reported as
candidate aliases. A human (or agent) reviews the report and adds the
winning terms to the T-Box ``aliases``, then reindexes.
"""

from __future__ import annotations

import re
from typing import Optional

import sqlalchemy as sa

_FEEDBACK_DDL = """
CREATE TABLE IF NOT EXISTS ontoda.recall_feedback (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant        TEXT NOT NULL DEFAULT 'default',
    snapshot_hash TEXT NOT NULL,
    query         TEXT NOT NULL,
    concept       TEXT NOT NULL,
    liked         BOOLEAN NOT NULL
)
"""

_WORD_RE = re.compile(r"[a-z0-9_]+")


def ensure_table(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS ontoda"))
        conn.execute(sa.text(_FEEDBACK_DDL))


def record(
    engine: sa.Engine,
    *,
    tenant: str,
    snapshot_hash: str,
    query: str,
    concept: str,
    liked: bool,
) -> int:
    ensure_table(engine)
    with engine.begin() as conn:
        return conn.execute(
            sa.text(
                """
                INSERT INTO ontoda.recall_feedback
                    (tenant, snapshot_hash, query, concept, liked)
                VALUES (:t, :h, :q, :c, :l)
                RETURNING id
                """
            ),
            {"t": tenant, "h": snapshot_hash, "q": query, "c": concept, "l": liked},
        ).scalar_one()


def report(engine: sa.Engine, min_downvotes: int = 1) -> list[dict]:
    """Concepts with repeated thumbs-down, plus candidate alias words."""
    ensure_table(engine)
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                """
                SELECT concept, query,
                       count(*) FILTER (WHERE NOT liked)  AS downvotes,
                       count(*) FILTER (WHERE liked)      AS upvotes
                FROM ontoda.recall_feedback
                GROUP BY concept, query
                HAVING count(*) FILTER (WHERE NOT liked) >= :min
                ORDER BY downvotes DESC
                """
            ),
            {"min": min_downvotes},
        ).all()
    result = []
    for concept, query, down, up in rows:
        words = sorted({w for w in _WORD_RE.findall(query.lower()) if len(w) > 1})
        result.append(
            {
                "concept": concept,
                "query": query,
                "downvotes": down,
                "upvotes": up,
                "suggested_aliases": words,
            }
        )
    return result
