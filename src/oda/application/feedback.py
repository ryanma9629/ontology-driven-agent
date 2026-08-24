"""Tenant-scoped feedback capture and quality reports."""

from __future__ import annotations

from typing import Any, Optional

import sqlalchemy as sa

from . import feedback_store


class FeedbackOperations:
    """Application boundary around the feedback persistence helpers."""

    def __init__(self, engine: sa.Engine, tenant: str, snapshot_hash: str, config: Any) -> None:
        self._engine = engine
        self._tenant = tenant
        self._snapshot_hash = snapshot_hash
        self._config = config

    def record(self, query: str, concept: str, liked: bool) -> dict:
        feedback_id = feedback_store.record(
            self._engine,
            tenant=self._tenant,
            snapshot_hash=self._snapshot_hash,
            query=query,
            concept=concept,
            liked=liked,
        )
        return {"feedback_id": feedback_id}

    def report(self, minimum: Optional[int] = None) -> dict:
        if minimum is None:
            minimum = self._config.service.feedback_min_downvotes
        return {"suggestions": feedback_store.report(self._engine, min_downvotes=minimum, tenant=self._tenant)}

    def record_question(self, question: str, succeeded: bool, attempts: Optional[list] = None) -> dict:
        feedback_id = feedback_store.record_question(
            self._engine,
            tenant=self._tenant,
            snapshot_hash=self._snapshot_hash,
            question=question,
            succeeded=succeeded,
            attempts=attempts,
        )
        return {"feedback_id": feedback_id}

    def question_report(self, minimum: Optional[int] = None) -> dict:
        if minimum is None:
            minimum = self._config.service.question_min_failures
        return {"failed_questions": feedback_store.question_report(self._engine, min_failures=minimum, tenant=self._tenant)}

    def error_report(self, minimum: Optional[int] = None) -> dict:
        if minimum is None:
            minimum = self._config.service.error_min_failures
        return {"error_modes": feedback_store.error_report(self._engine, min_failures=minimum, tenant=self._tenant)}
