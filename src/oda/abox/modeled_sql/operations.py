"""Catalog-pinned Modeled SQL query operations."""

from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from ...context.digest import build_digest
from ...errors import OdaError
from ...runtime.config import OdaConfig, QueryConfig
from ..backends.base import ABoxBackend, ABoxQueryDiagnostics, CompiledABoxQuery
from .catalog import SemanticCatalog
from .execute import ExecutedModeledQuery
from .validate import ValidatedModeledQuery, parse_and_validate_modeled_sql


class ModeledQueryOperations:
    """Validate, compile, and execute one catalog-pinned Modeled query."""

    def __init__(
        self,
        *,
        catalog: SemanticCatalog,
        backend: ABoxBackend,
        config: OdaConfig,
        snapshot_hash: str,
        emit: Callable[..., None],
    ) -> None:
        self._catalog = catalog
        self._backend = backend
        self._config = config
        self._snapshot_hash = snapshot_hash
        self._emit = emit
        self._exploration_token = object()
        self._preflights: dict[str, tuple[float, str, str, QueryConfig, ValidatedModeledQuery, CompiledABoxQuery, bool, bool]] = {}
        self._preflight_attempts: dict[str, int] = {}
        self._preflight_inflight: set[str] = set()
        self._preflight_lock = threading.Lock()

    def query(
        self,
        sql: str | None,
        parameters: dict[str, Any] | None = None,
        *,
        digest: bool = True,
        include_refs: bool = False,
        mode: Literal["execute", "validate"] = "execute",
        expected_schema_ver: str | None = None,
        preflight_id: str | None = None,
        principal: str = "service",
    ) -> dict:
        """Execute or statically validate one catalog-pinned Modeled SQL statement."""
        if mode not in ("execute", "validate"):
            raise OdaError("validation_error", "query mode must be execute or validate")
        if preflight_id is not None:
            if mode != "execute" or sql is not None or parameters is not None or expected_schema_ver is not None:
                raise OdaError("preflight_authorization_rejected", "Execute a preflight_id without SQL, parameters, or schema preconditions.", "Run a new static preflight.")
            return self.execute_preflight(preflight_id, principal=principal)
        if sql is None:
            raise OdaError("validation_error", "Modeled SQL is required")
        if expected_schema_ver is not None and expected_schema_ver != self._snapshot_hash:
            raise OdaError(
                "schema_version_mismatch",
                "The expected ontology version does not match the active catalog.",
                "Re-read the ontology and author the query against its current schema_ver.",
                {
                    "failure_stage": "schema_precondition",
                    "repair_class": "schema_mapping_required",
                    "schema_ver": self._snapshot_hash,
                },
            )
        validated, compiled = self._compile(sql, parameters)
        if mode == "validate":
            token = secrets.token_urlsafe(32)
            with self._preflight_lock:
                now = time.monotonic()
                self._preflights = {key: value for key, value in self._preflights.items() if value[0] > now}
                self._preflight_attempts = {key: value for key, value in self._preflight_attempts.items() if key in self._preflights}
                if len(self._preflights) >= 512:
                    oldest = next(iter(self._preflights))
                    self._preflights.pop(oldest)
                    self._preflight_attempts.pop(oldest, None)
                self._preflights[token] = (now + 120, principal, self._snapshot_hash, self._config.query.model_copy(deep=True), validated, compiled, digest, include_refs)
            return {
                "mode": "validate",
                "valid": True,
                "validation_scope": "static",
                "schema_ver": self._snapshot_hash,
                "columns": self._columns(validated),
                "effective_limit": compiled.effective_limit,
                "preflight_id": token,
            }

        canonical_sql = validated.ast.sql(dialect="", pretty=False)
        physical_sql = self._physical_diagnostics(compiled)
        result = self._backend.execute(compiled, validated.bound_parameters, self._config.query)
        self._record_execution(canonical_sql, physical_sql, result)
        return self._response(
            canonical_sql,
            validated.bound_parameters,
            validated,
            compiled,
            result,
            digest=digest,
            include_refs=include_refs,
        )

    def execute_preflight(self, preflight_id: str, *, principal: str = "service") -> dict:
        with self._preflight_lock:
            entry = self._preflights.get(preflight_id)
            if entry is None or entry[0] <= time.monotonic() or entry[1] != principal or entry[2] != self._snapshot_hash or entry[3] != self._config.query or self._preflight_attempts.get(preflight_id, 0) >= 2 or preflight_id in self._preflight_inflight:
                raise OdaError("preflight_authorization_rejected", "Preflight authorization is invalid or expired.", "Run a new static preflight.", {"failure_stage": "preflight_authorization"})
            self._preflight_attempts[preflight_id] = self._preflight_attempts.get(preflight_id, 0) + 1
            self._preflight_inflight.add(preflight_id)
        _, _, _, budget, validated, compiled, digest, include_refs = entry
        canonical_sql = validated.ast.sql(dialect="", pretty=False)
        physical_sql = self._physical_diagnostics(compiled)
        try:
            result = self._backend.execute(compiled, validated.bound_parameters, budget)
        except BaseException:
            with self._preflight_lock:
                self._preflight_inflight.discard(preflight_id)
            raise
        with self._preflight_lock:
            self._preflights.pop(preflight_id, None)
            self._preflight_attempts.pop(preflight_id, None)
            self._preflight_inflight.discard(preflight_id)
        self._record_execution(canonical_sql, physical_sql, result)
        return self._response(canonical_sql, validated.bound_parameters, validated, compiled, result, digest=digest, include_refs=include_refs)

    def _execute_exploration(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery]:
        """Execute catalog-generated exploration SQL with private key access."""
        canonical_sql, physical_sql, result, _ = self._execute(
            sql,
            parameters,
            exploration_token=self._exploration_token,
        )
        return canonical_sql, physical_sql, result

    def _compile(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        exploration_token: object | None = None,
    ) -> tuple[ValidatedModeledQuery, CompiledABoxQuery]:
        values: Mapping[str, object] = {} if parameters is None else parameters
        try:
            validated = parse_and_validate_modeled_sql(
                sql,
                values,
                self._catalog,
                self._config.query,
                _allows_internal_exploration_keys=(exploration_token is self._exploration_token),
                _reject_caller_internal_vocabulary=(exploration_token is not self._exploration_token),
            )
        except OdaError as exc:
            exc.details = {"failure_stage": "semantic_validation", **(exc.details or {})}
            raise
        try:
            compiled = self._backend.compile(validated, self._catalog)
        except OdaError as exc:
            exc.details = {"failure_stage": "physical_compilation", **(exc.details or {})}
            raise
        return validated, compiled

    def _execute(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        exploration_token: object | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery, Mapping[str, object]]:
        validated, compiled = self._compile(sql, parameters, exploration_token=exploration_token)
        result = self._backend.execute(compiled, validated.bound_parameters, self._config.query)
        return (
            validated.ast.sql(dialect="", pretty=False),
            self._physical_diagnostics(compiled),
            result,
            validated.bound_parameters,
        )

    def _physical_diagnostics(self, compiled: CompiledABoxQuery) -> str:
        if isinstance(self._backend, ABoxQueryDiagnostics):
            return self._backend.diagnostic_sql(compiled) or ""
        return ""

    @staticmethod
    def _columns(validated: ValidatedModeledQuery) -> list[dict[str, str]]:
        return [
            {"name": label, "type": validated.output_types[label]}
            for label in validated.output_labels
        ]

    def _record_execution(
        self,
        canonical_sql: str,
        physical_sql: str,
        result: ExecutedModeledQuery,
    ) -> None:
        from ...runtime.metrics import get_metrics

        get_metrics().inc("oda_query_rows_total", value=len(result.items), tool="query_abox")
        for reason in result.truncation_reasons:
            get_metrics().inc("oda_query_truncations_total", reason=reason.partition(":")[0])
        self._emit(
            "query_abox",
            modeled_sql=canonical_sql,
            physical_sql=physical_sql,
            rows=len(result.items),
            truncated=result.truncated,
            items=result.items,
        )

    def _response(
        self,
        canonical_sql: str,
        bound_parameters: Mapping[str, object],
        validated: ValidatedModeledQuery,
        compiled: CompiledABoxQuery,
        result: ExecutedModeledQuery,
        *,
        digest: bool,
        include_refs: bool,
    ) -> dict:
        from ...runtime.tracing import get_tracer

        with get_tracer().start_as_current_span("service:query") as span:
            span.set_attribute("rows", len(result.items))
            span.set_attribute("truncated", result.truncated)
            span.set_attribute("oda.rows", len(result.items))
            span.set_attribute("oda.truncated", result.truncated)
            span.set_attribute("oda.truncation_reasons", result.truncation_reasons)
            return self._build_response(
                canonical_sql,
                bound_parameters,
                validated,
                compiled,
                result,
                digest=digest,
                include_refs=include_refs,
            )

    def _build_response(
        self,
        canonical_sql: str,
        bound_parameters: Mapping[str, object],
        validated: ValidatedModeledQuery,
        compiled: CompiledABoxQuery,
        result: ExecutedModeledQuery,
        *,
        digest: bool,
        include_refs: bool,
    ) -> dict:
        response: dict[str, Any] = {
            "items": result.items,
            "truncated": result.truncated,
            "metadata": {
                "schema_ver": self._snapshot_hash,
                "columns": self._columns(validated),
                "effective_limit": compiled.effective_limit,
                "truncation_reasons": list(result.truncation_reasons),
                "reference_level": (
                    "none" if not include_refs else "row" if result.keys is not None else "query"
                ),
            },
        }
        if include_refs:
            reference = {
                "fingerprint": _query_fingerprint(canonical_sql, bound_parameters, self._snapshot_hash),
                "schema_ver": self._snapshot_hash,
            }
            if result.keys is not None:
                response["items"] = [
                    {**item, "ref": {**reference, "row_key": key}}
                    for item, key in zip(result.items, result.keys)
                ]
            else:
                response["ref"] = reference
        if digest:
            config = self._config.digest
            response["digest"] = build_digest(
                result.items,
                result.truncated,
                max_distinct=config.max_distinct,
                max_values=config.max_values,
            )
        return response


def _query_fingerprint(sql: str, parameters: Mapping[str, object], snapshot_hash: str) -> str:
    canonical = json.dumps(
        {
            "sql": sql,
            "parameters": to_jsonable_python(parameters),
            "snapshot_hash": snapshot_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
