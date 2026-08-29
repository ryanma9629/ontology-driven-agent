"""The transport-agnostic Oda service: one T-Box + the query/recall engines.

Both the REST and MCP transports call these methods; the SPEC §8 envelope
is applied at the transport layer (``oda.transport.rest.envelope``).
"""

from __future__ import annotations

import hashlib
import json
import math
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Mapping, Optional

import httpx
import sqlalchemy as sa
from pydantic_core import to_jsonable_python

from ..abox.actions.operations import ActionOperations, _action_key_params
from ..abox.exploration import ExplorationOperations
from ..abox.modeled_sql.catalog import compile_semantic_catalog
from ..abox.modeled_sql.execute import ExecutedModeledQuery, ModeledSqlExecutor
from ..abox.modeled_sql.rewrite import rewrite_modeled_sql
from ..abox.modeled_sql.validate import parse_and_validate_modeled_sql
from ..context.digest import build_digest
from ..context.recall import HashEmbedder, RecallIndex, tbox_hash
from ..context.recall.embed import Embedder
from ..context.relate import relate_paths, summarize
from ..context.recall.index import OntologyKind
from ..errors import OdaError
from ..rules.introspection import RuleIntrospection
from ..runtime.config import DEFAULT_CONFIG, OdaConfig
from ..tbox.loader import load_tbox
from ..tbox.model import TBox
from .admission import AdmissionController
from .feedback import FeedbackOperations
from .readiness import readiness


def _recall_int(value: Any, field: str) -> Optional[int]:
    """Normalize raw LLM integer arguments before they reach RecallIndex."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise OdaError("validation_error", f"{field} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError as exc:
            raise OdaError("validation_error", f"{field} must be an integer") from exc
    raise OdaError("validation_error", f"{field} must be an integer")


def _recall_float(value: Any, field: str) -> Optional[float]:
    """Normalize raw LLM numeric arguments before they reach RecallIndex."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise OdaError("validation_error", f"{field} must be a number")
    if isinstance(value, (int, float)):
        normalized = float(value)
    elif isinstance(value, str):
        try:
            normalized = float(value.strip())
        except ValueError as exc:
            raise OdaError("validation_error", f"{field} must be a number") from exc
    else:
        raise OdaError("validation_error", f"{field} must be a number")
    if not math.isfinite(normalized):
        raise OdaError("validation_error", f"{field} must be a finite number")
    return normalized


class OdaService:
    """Owns the T-Box, the PostgreSQL engine, and the query/recall engines."""

    def __init__(
        self,
        tbox: TBox,
        engine: sa.Engine,
        allow_write_actions: bool = False,
        embedder: Optional[Embedder] = None,
        tenant: str = "default",
        http_client: Optional[httpx.Client] = None,
        http_secrets: Optional[dict] = None,
        config: Optional[OdaConfig] = None,
    ) -> None:
        self.tbox = tbox
        self.snapshot_hash = tbox_hash(tbox)
        self.semantic_catalog = compile_semantic_catalog(tbox, self.snapshot_hash)
        self.allow_write_actions = allow_write_actions
        self._tenant = tenant
        self._engine = engine
        self._config = config or DEFAULT_CONFIG
        self._admission = AdmissionController(self._config.rate_limit)
        rc = self._config.recall
        self._modeled_sql_executor = ModeledSqlExecutor(engine)
        self._recall = RecallIndex(
            engine,
            embedder or HashEmbedder(),
            threshold=rc.threshold,
            token_budget=rc.token_budget,
            hard_cap=rc.hard_cap,
            top_k=rc.top_k,
        )
        self._indexed = False
        self._listener: Optional[Callable[[str, dict], None]] = None
        self._scoped_listener: ContextVar[Optional[Callable[[str, dict], None]]] = (
            ContextVar("oda_scoped_listener", default=None)
        )
        self._init_lock = threading.Lock()  # parallel tool calls share init paths
        # This identity token is never accepted by the public ``query`` API.
        # Only the fixed exploration callback below can opt into the narrowly
        # scoped root-key aggregate capability.
        self._exploration_query_token = object()
        self._exploration = ExplorationOperations(
            tbox=self.tbox,
            catalog=self.semantic_catalog,
            query_modeled_sql=self._execute_exploration_modeled_sql,
            config=self._config,
            emit=self._emit,
        )
        self._introspection = RuleIntrospection(self.tbox)
        self._actions = ActionOperations(
            tbox=self.tbox,
            engine=self._engine,
            tenant=self._tenant,
            allow_write_actions=self.allow_write_actions,
            http_client=http_client,
            http_secrets=http_secrets,
            init_lock=self._init_lock,
            emit=self._emit,
        )
        self._feedback = FeedbackOperations(
            engine=self._engine,
            tenant=self._tenant,
            snapshot_hash=self.snapshot_hash,
            config=self._config,
        )

    def set_listener(self, listener: Optional[Callable[[str, dict], None]]) -> None:
        """Attach a process-wide diagnostic listener for direct service users."""
        self._listener = listener

    @contextmanager
    def trace_listener(self, listener: Callable[[str, dict], None]):
        """Route one invocation's diagnostics without mutating global state."""
        token = self._scoped_listener.set(listener)
        try:
            yield
        finally:
            self._scoped_listener.reset(token)

    def _emit(self, kind: str, **payload: Any) -> None:
        listener = self._scoped_listener.get() or self._listener
        if listener is not None:
            listener(kind, payload)

    @classmethod
    def from_config(
        cls,
        tbox_path: str,
        dsn: str,
        allow_write_actions: bool = False,
        embedder: Optional[Embedder] = None,
        statement_timeout_ms: Optional[int] = None,
        tenant: str = "default",
        http_secrets: Optional[dict] = None,
        config: Optional[OdaConfig] = None,
    ) -> "OdaService":
        """Build a service from a T-Box file and a SQLAlchemy DSN.

        The embedder comes from ``embedder`` when given, otherwise from
        the environment (see ``recall.embedder_from_env``). The statement
        timeout (SPEC §9, default 5000 ms) is applied per connection.
        """
        from ..context.recall.factory import embedder_from_env

        if statement_timeout_ms is None:
            statement_timeout_ms = (config or DEFAULT_CONFIG).engine.statement_timeout_ms
        tbox = load_tbox(tbox_path)
        engine = sa.create_engine(
            dsn,
            connect_args={"options": f"-c statement_timeout={statement_timeout_ms}"},
            pool_size=(config or DEFAULT_CONFIG).engine.pool_size,
            max_overflow=(config or DEFAULT_CONFIG).engine.max_overflow,
            pool_timeout=(config or DEFAULT_CONFIG).engine.pool_timeout_seconds,
            pool_recycle=(config or DEFAULT_CONFIG).engine.pool_recycle_seconds,
            pool_pre_ping=(config or DEFAULT_CONFIG).engine.pool_pre_ping,
        )
        return cls(
            tbox,
            engine,
            allow_write_actions=allow_write_actions,
            embedder=(
                embedder
                if embedder is not None
                else embedder_from_env(config=config)
            ),
            tenant=tenant,
            http_secrets=http_secrets,
            config=config,
        )

    def admit_tool(self, tool: str):
        """Acquire the per-tenant transport admission lease for one tool call."""
        return self._admission.admit(tool)

    def readiness(self) -> dict:
        """Check dependencies that must be available before serving tools."""
        return readiness(self.tbox, self._engine)

    # -- recall ---------------------------------------------------------

    def _ensure_indexed(self) -> None:
        if not self._indexed:
            with self._init_lock:
                if not self._indexed:
                    self._recall.index_tbox(self.tbox, self.snapshot_hash)
                    self._indexed = True

    def recall(
        self,
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        kinds: Optional[list[str]] = None,
    ) -> dict:
        if not isinstance(query, str):
            raise OdaError("validation_error", "query must be a string")
        if domain is not None and not isinstance(domain, str):
            raise OdaError("validation_error", "domain must be a string")
        if kinds is not None and (not isinstance(kinds, list) or any(not isinstance(kind, str) for kind in kinds)):
            raise OdaError("validation_error", "kinds must be a list of strings")
        top_k = _recall_int(top_k, "top_k")
        threshold = _recall_float(threshold, "threshold")
        token_budget = _recall_int(token_budget, "token_budget")
        rc = self._config.recall
        if top_k is None:
            top_k = rc.top_k
        if threshold is None:
            threshold = rc.threshold
        if token_budget is None:
            token_budget = rc.token_budget
        self._ensure_indexed()
        result = self._recall.recall(
            self.tbox,
            self.snapshot_hash,
            query,
            top_k=top_k,
            domain=domain,
            threshold=threshold,
            token_budget=token_budget,
            kinds=kinds,
        )
        from ..runtime.metrics import get_metrics
        from ..runtime.tracing import get_tracer

        metrics = get_metrics()
        metrics.inc("oda_recall_cards_total", value=len(result.cards), tool="find_ontology_entities")
        metrics.inc("oda_recall_exact_total", value=result.exact_matches, tool="find_ontology_entities")
        with get_tracer().start_as_current_span("service:recall") as span:
            span.set_attribute("cards", len(result.cards))
            span.set_attribute("exact_matches", result.exact_matches)
            cards = [
                {
                    "kind": card.kind,
                    "name": card.name,
                    "domains": list(card.domains),
                    "description": card.description,
                    "payload": {
                        **card.payload,
                        **({"links": {
                        name: {"target": target, "cardinality": cardinality}
                        for name, (target, cardinality) in card.payload.get("links", {}).items()
                        }} if card.kind == "object_type" else {}),
                    },
                    "score": card.score,
                }
                for card in result.cards
            ]
            self._emit(
                "find_ontology_entities", query=query, cards=cards, exact=result.exact_matches
            )
            return {"cards": cards, "exact_matches": result.exact_matches}

    # -- sample --------------------------------------------------------

    def sample(self, concept: str, limit: Optional[int] = None) -> dict:
        return self._exploration.sample(concept, limit)

    # -- exploration helpers ---------------------------------------------

    def find_properties(self, property: str) -> dict:
        return self._exploration.find_properties(property)

    def list_ontology_entities(
        self, domain: Optional[str] = None, kind: OntologyKind | None = None
    ) -> dict:
        concepts = self._exploration.list_ontology_entities(domain, kind)["concepts"]
        if kind in (None, "rule"):
            concepts.extend(self._introspection.list_rules(domain))
        return {"concepts": concepts}

    def profile_property_stats(
        self, concept: str, property: Optional[str] = None
    ) -> dict:
        """Shape statistics for a concept's properties: row count, non-null,
        distinct, null_rate, and (for numeric) min/max/avg.

        With ``property`` given it returns the single column's stats; without,
        stats for every direct property plus the instance key.
        """
        return self._exploration.profile_property_stats(concept, property)

    # -- profile_property_values & expand --------------------------------------

    def profile_property_values(self, concept: str, property: Optional[str] = None, limit: Optional[int] = None) -> dict:
        """Distinct values of a property (with counts), or of all scalar
        properties when *property* is omitted (SPEC §7: ``profile_property_values``).
        """
        return self._exploration.profile_property_values(concept, property, limit)

    # -- relate (T-Box path search) ------------------------------------

    def relate(
        self,
        concept_a: str,
        concept_b: str,
        kind_a: OntologyKind | None = None,
        kind_b: OntologyKind | None = None,
    ) -> dict:
        rc = self._config.relate
        paths = relate_paths(
            self.semantic_catalog, concept_a, concept_b,
            max_depth=rc.max_path_depth, max_paths=rc.max_paths,
            kind_start=kind_a, kind_goal=kind_b,
        )
        counts: dict[tuple[str, str], Any] = {}
        for path in paths:
            for hop in path:
                key = (hop["to_kind"], hop["to"])
                if key not in counts:
                    counts[key] = self._count_concept(hop["to"]) if hop["to_kind"] == "object_type" else None
        result_paths = []
        for path in paths:
            concepts, summary = summarize(path)
            result_paths.append(
                {
                    "concepts": concepts,
                    "nodes": [
                        {"name": path[0]["from"], "kind": path[0]["from_kind"]},
                        *[{"name": hop["to"], "kind": hop["to_kind"]} for hop in path],
                    ],
                    "hops": [
                        {**hop, "count": counts[(hop["to_kind"], hop["to"])]} for hop in path
                    ],
                    "summary": summary,
                }
            )
        self._emit("find_entity_paths", a=concept_a, b=concept_b, paths=len(result_paths))
        return {"paths": result_paths}

    def _count_concept(self, name: str) -> Optional[int]:
        """Row count of an object type's source table (None when uncountable)."""
        return self._exploration.count_concept(name)

    # -- expand ---------------------------------------------------------

    def expand(self, concept: str, kind: OntologyKind | None = None) -> dict:
        resolved = self._introspection.resolve(concept, kind)
        if resolved.kind == "rule":
            return self._introspection.expand_rule(resolved.name, self.snapshot_hash)
        result = self._exploration.expand(resolved.name)
        result["concept"]["kind"] = "object_type"
        return result

    # -- query ----------------------------------------------------------

    def _execute_modeled_sql(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        _exploration_token: object | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery]:
        """Run only caller text through the catalog-pinned SQL safety pipeline."""
        values: Mapping[str, object] = {} if parameters is None else parameters
        validated = parse_and_validate_modeled_sql(
            sql,
            values,
            self.semantic_catalog,
            self._config.query,
            _allows_internal_exploration_keys=(
                _exploration_token is self._exploration_query_token
            ),
        )
        physical = rewrite_modeled_sql(validated, self.semantic_catalog)
        result = self._modeled_sql_executor.execute(
            physical,
            values,
            self._config.query,
        )
        return validated.ast.sql(dialect="", pretty=False), physical.sql, result

    def _execute_exploration_modeled_sql(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery]:
        """Run catalog-generated exploration SQL with its private capability."""
        return self._execute_modeled_sql(
            sql,
            parameters,
            _exploration_token=self._exploration_query_token,
        )

    def query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        digest: bool = True,
        include_refs: bool = False,
    ) -> dict:
        """Execute one catalog-pinned Modeled SQL statement.

        The façade deliberately accepts only SQL text and separately bound values.
        Parsed, validated, and rewritten capability objects stay internal to this
        service so callers cannot bypass the semantic read profile.
        """
        values: dict[str, Any] = {} if parameters is None else parameters
        canonical_sql, physical_sql, result = self._execute_modeled_sql(sql, values)
        from ..runtime.metrics import get_metrics
        from ..runtime.tracing import get_tracer

        get_metrics().inc(
            "oda_query_rows_total", value=len(result.items), tool="query_abox"
        )
        for reason in result.truncation_reasons:
            get_metrics().inc(
                "oda_query_truncations_total", reason=reason.partition(":")[0]
            )
        self._emit(
            "query_abox",
            modeled_sql=canonical_sql,
            physical_sql=physical_sql,
            rows=len(result.items),
            truncated=result.truncated,
            items=result.items,
        )
        with get_tracer().start_as_current_span("service:query") as span:
            span.set_attribute("rows", len(result.items))
            span.set_attribute("truncated", result.truncated)
            span.set_attribute("oda.rows", len(result.items))
            span.set_attribute("oda.truncated", result.truncated)
            span.set_attribute("oda.truncation_reasons", result.truncation_reasons)
            response = {
                "items": result.items,
                "truncated": result.truncated,
            }
            if include_refs:
                # answer-level attribution: query fingerprint + schema version,
                # with per-row instance keys for row-level results
                ref = {
                    "fingerprint": _query_fingerprint(canonical_sql, values, self.snapshot_hash),
                    "schema_ver": self.snapshot_hash,
                }
                if result.keys is not None:
                    response["items"] = [
                        {**item, "ref": {**ref, "row_key": key}}
                        for item, key in zip(result.items, result.keys)
                    ]
                else:
                    response["ref"] = ref
            if digest:
                dc = self._config.digest
                response["digest"] = build_digest(
                    result.items, result.truncated,
                    max_distinct=dc.max_distinct, max_values=dc.max_values,
                )
            return response

    # -- actions --------------------------------------------------------

    def invoke_action(
        self,
        concept: str,
        action_name: str,
        key: Any,
        args: Optional[dict] = None,
        idempotency_key: Optional[str] = None,
        approval_id: Optional[int] = None,
        dry_run: bool = False,
    ) -> dict:
        return self._actions.invoke(
            concept=concept,
            action_name=action_name,
            key=key,
            args=args,
            idempotency_key=idempotency_key,
            approval_id=approval_id,
            dry_run=dry_run,
        )

    def list_approvals(self, status: Optional[str] = None) -> list[dict]:
        return self._actions.list_approvals(status=status)

    def approve_approval(self, approval_id: int) -> dict:
        return self._actions.approve(approval_id)

    def deny_approval(self, approval_id: int) -> dict:
        return self._actions.deny(approval_id)

    # -- feedback (SPEC §13: recall quality loop) -----------------------

    def recall_feedback(self, query: str, concept: str, liked: bool) -> dict:
        return self._feedback.record(query, concept, liked)

    def feedback_report(self, min_downvotes: Optional[int] = None) -> dict:
        return self._feedback.report(min_downvotes)

    def record_question(
        self, question: str, succeeded: bool, attempts: Optional[list] = None
    ) -> dict:
        return self._feedback.record_question(question, succeeded, attempts)

    def question_feedback_report(self, min_failures: Optional[int] = None) -> dict:
        return self._feedback.question_report(min_failures)

    def error_report(self, min_failures: Optional[int] = None) -> dict:
        """Dominant failure modes (tool x error_code) from failed questions."""
        return self._feedback.error_report(min_failures)

    # -- domains --------------------------------------------------------

    def domains(self) -> dict:
        return {
            "domains": [
                {
                    "name": name,
                    "description": description,
                    "object_type_count": sum(ot.domain == name for ot in self.tbox.object_types.values()),
                    "rule_count": sum(name in rule.domains for rule in self.tbox.rules.values()),
                }
                for name, description in self.tbox.domains.items()
            ]
        }


def _query_fingerprint(
    sql: str,
    parameters: Mapping[str, object],
    snapshot_hash: str,
) -> str:
    """Fingerprint canonical Modeled SQL, values, and its T-Box snapshot."""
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
