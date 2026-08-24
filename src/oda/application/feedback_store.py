"""Recall feedback loop (SPEC §13): capture thumbs up/down, suggest aliases.

Thumbs-down feedback on a query/concept pair is the signal that the exact
match vocabulary is missing a term: the query words are reported as
candidate aliases. A human (or agent) reviews the report and adds the
winning terms to the T-Box ``aliases``, then reindexes.
"""

from __future__ import annotations

import json
import re
from typing import Optional

import sqlalchemy as sa

_FEEDBACK_DDL = """
CREATE TABLE IF NOT EXISTS oda.recall_feedback (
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


_QUESTION_DDL = """
CREATE TABLE IF NOT EXISTS oda.question_feedback (
    id            BIGSERIAL PRIMARY KEY,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    tenant        TEXT NOT NULL DEFAULT 'default',
    snapshot_hash TEXT NOT NULL,
    question      TEXT NOT NULL,
    succeeded     BOOLEAN NOT NULL,
    attempts      JSONB NOT NULL DEFAULT '[]'
)
"""


def ensure_table(engine: sa.Engine) -> None:
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE SCHEMA IF NOT EXISTS oda"))
        conn.execute(sa.text(_FEEDBACK_DDL))
        conn.execute(sa.text(_QUESTION_DDL))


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
                INSERT INTO oda.recall_feedback
                    (tenant, snapshot_hash, query, concept, liked)
                VALUES (:t, :h, :q, :c, :l)
                RETURNING id
                """
            ),
            {"t": tenant, "h": snapshot_hash, "q": query, "c": concept, "l": liked},
        ).scalar_one()


def report(
    engine: sa.Engine, min_downvotes: int = 1, tenant: Optional[str] = None
) -> list[dict]:
    """Concepts with repeated thumbs-down, plus candidate alias words."""
    ensure_table(engine)
    tenant_filter = "WHERE tenant = :tenant" if tenant is not None else ""
    params = {"min": min_downvotes}
    if tenant is not None:
        params["tenant"] = tenant
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                f"""
                SELECT concept, query,
                       count(*) FILTER (WHERE NOT liked)  AS downvotes,
                       count(*) FILTER (WHERE liked)      AS upvotes
                FROM oda.recall_feedback
                {tenant_filter}
                GROUP BY concept, query
                HAVING count(*) FILTER (WHERE NOT liked) >= :min
                ORDER BY downvotes DESC
                """
            ),
            params,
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


def record_question(
    engine: sa.Engine,
    *,
    tenant: str,
    snapshot_hash: str,
    question: str,
    succeeded: bool,
    attempts: Optional[list] = None,
) -> int:
    """Record one agent question outcome (SPEC §13: failed-question feedback)."""
    ensure_table(engine)
    with engine.begin() as conn:
        return conn.execute(
            sa.text(
                """
                INSERT INTO oda.question_feedback
                    (tenant, snapshot_hash, question, succeeded, attempts)
                VALUES (:t, :h, :q, :s, CAST(:a AS jsonb))
                RETURNING id
                """
            ),
            {
                "t": tenant,
                "h": snapshot_hash,
                "q": question,
                "s": succeeded,
                "a": json.dumps(attempts or []),
            },
        ).scalar_one()


def question_report(
    engine: sa.Engine, min_failures: int = 2, tenant: Optional[str] = None
) -> list[dict]:
    """Repeatedly-failed questions, with the latest attempt trace."""
    ensure_table(engine)
    tenant_filter = "WHERE tenant = :tenant" if tenant is not None else ""
    params = {"min": min_failures}
    if tenant is not None:
        params["tenant"] = tenant
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                f"""
                SELECT question,
                       count(*) FILTER (WHERE NOT succeeded) AS failures,
                       count(*) FILTER (WHERE succeeded)     AS successes,
                       (array_agg(attempts ORDER BY id DESC)
                            FILTER (WHERE NOT succeeded))[1] AS last_attempts
                FROM oda.question_feedback
                {tenant_filter}
                GROUP BY question
                HAVING count(*) FILTER (WHERE NOT succeeded) >= :min
                ORDER BY failures DESC
                """
            ),
            params,
        ).all()
    return [
        {
            "question": question,
            "failures": failures,
            "successes": successes,
            "last_attempts": last_attempts,
        }
        for question, failures, successes, last_attempts in rows
    ]


def error_report(
    engine: sa.Engine, min_failures: int = 1, tenant: Optional[str] = None
) -> list[dict]:
    """Failed tool calls aggregated by (tool, error_code).

    Reads the ``attempts`` JSONB of failed questions (each attempt carries
    ``{tool, ok, error_code, ...}``); surfaces which failure modes dominate
    so the model/T-Box can be improved (F2: failure self-healing).
    """
    ensure_table(engine)
    tenant_filter = "AND tenant = :tenant" if tenant is not None else ""
    params = {"min": min_failures}
    if tenant is not None:
        params["tenant"] = tenant
    with engine.connect() as conn:
        rows = conn.execute(
            sa.text(
                f"""
                SELECT attempt->>'tool'            AS tool,
                       attempt->>'error_code'      AS error_code,
                       count(*)                    AS failures
                FROM oda.question_feedback,
                     jsonb_array_elements(attempts) AS attempt
                WHERE NOT succeeded
                  {tenant_filter}
                  AND attempt->>'ok' = 'false'
                  AND attempt->>'error_code' IS NOT NULL
                  AND attempt->>'error_code' != ''
                GROUP BY tool, error_code
                HAVING count(*) >= :min
                ORDER BY failures DESC, tool, error_code
                """
            ),
            params,
        ).all()
    return [
        {"tool": tool, "error_code": error_code, "failures": failures}
        for tool, error_code, failures in rows
    ]
