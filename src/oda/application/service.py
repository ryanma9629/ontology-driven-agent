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
from typing import Any, Callable, Optional

import httpx
import sqlalchemy as sa
from pydantic_core import to_jsonable_python

from ..abox.actions.operations import ActionOperations, _action_key_params
from ..abox.backends.relational.compiler import _JSONPATH_RE, _SIMPLE_IDENT_RE, build_query
from ..abox.backends.relational.executor import QueryExecutor
from ..abox.backends.relational.rule_compiler import RelationalRulePlanOptimizer
from ..abox.exploration import ExplorationOperations
from ..abox.query.dsl import Query
from ..context.digest import build_digest
from ..context.planning import QueryPlanner
from ..context.recall import HashEmbedder, RecallIndex, tbox_hash
from ..context.recall.embed import Embedder
from ..context.relate import relate_paths, summarize
from ..context.recall.index import OntologyKind
from ..errors import OdaError
from ..rules.evaluator import RuleEvaluator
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
        self.allow_write_actions = allow_write_actions
        self._tenant = tenant
        self._engine = engine
        self._config = config or DEFAULT_CONFIG
        self._admission = AdmissionController(self._config.rate_limit)
        rc = self._config.recall
        self._executor = QueryExecutor(engine)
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
        self._exploration = ExplorationOperations(
            tbox=self.tbox,
            engine=self._engine,
            executor=self._executor,
            config=self._config,
            emit=self._emit,
        )
        self._introspection = RuleIntrospection(self.tbox)
        self._rule_evaluator = RuleEvaluator(
            self.tbox,
            self.snapshot_hash,
            lambda query, **kwargs: self.query(query, **kwargs),
            max_steps=self._config.rules.max_steps,
            max_dependency_depth=self._config.rules.max_dependency_depth,
            max_subjects_per_call=self._config.rules.max_subjects_per_call,
            max_intermediate_rows=self._config.rules.max_intermediate_rows,
            max_matches_per_page=self._config.rules.max_matches_per_page,
            timeout_seconds=self._config.rules.timeout_seconds,
            optimizer=RelationalRulePlanOptimizer(self.tbox, self._engine),
            emit=self._emit,
        )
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
        self._planner = QueryPlanner(
            tbox=self.tbox,
            recall=self.recall,
            relate=self.relate,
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
        return readiness(self.tbox, self._engine, self._rule_evaluator)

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

    # -- plan_abox_query (grounded query authoring) -------------------------

    def plan_abox_query(self, intent: str, hints: Optional[dict] = None) -> dict:
        """Compile explicit analytical hints into 1-3
        validated candidate DSLs (SPEC §7: ``plan_abox_query``).

        The model supplies the semantic intent and structured anchors
        (concepts / path / group_by / aggregate / where / top_n /
        order_by); this layer resolves concept names, validates property
        paths against the T-Box, and returns candidates that are guaranteed
        to parse (and usually execute). Short unresolved property names
        return candidate dotted paths for the caller to choose; this layer
        does not infer business meaning from natural-language keywords.
        """
        return self._planner.plan(intent, hints)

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
            self.tbox, concept_a, concept_b,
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
            return self._introspection.expand_rule(
                resolved.name,
                self.snapshot_hash,
                self._rule_evaluator.backend_available(resolved.name),
            )
        result = self._exploration.expand(resolved.name)
        result["concept"]["kind"] = "object_type"
        return result

    # -- query ----------------------------------------------------------

    def query(
        self,
        query: dict,
        cursor: Optional[str] = None,
        digest: bool = True,
        include_refs: bool = False,
    ) -> dict:
        parsed = Query.model_validate(query)
        qc = self._config.query
        compiled = build_query(
            self.tbox, parsed, include_refs=include_refs,
            max_depth=qc.max_depth,
            max_rows=qc.max_rows,
            max_offset=qc.max_offset,
            max_projection_columns=qc.max_projection_columns,
            max_traverse_links=qc.max_traverse_links,
            max_deferred_traverse_rows=qc.max_deferred_traverse_rows,
            max_response_bytes=qc.max_response_bytes,
        )
        result = self._executor.execute(compiled, cursor=cursor)
        from ..runtime.metrics import get_metrics
        from ..runtime.tracing import get_tracer

        get_metrics().inc(
            "oda_query_rows_total", value=len(result.items), tool="query_abox"
        )
        for reason in result.truncation_reasons:
            get_metrics().inc(
                "oda_query_truncations_total", reason=reason.partition(":")[0]
            )
        from sqlalchemy.dialects import postgresql

        sql_literal = None
        if self._listener is not None:
            sql_literal = str(
                compiled.statement.compile(
                    dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
                )
            )
        self._emit(
            "query_abox",
            dsl=query,
            sql=str(compiled.statement.compile(dialect=postgresql.dialect())),
            sql_literal=sql_literal,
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
                "next_cursor": result.next_cursor,
            }
            if result.truncation_reasons:
                response["truncation_reasons"] = result.truncation_reasons
            if include_refs:
                # answer-level attribution: query fingerprint + schema version,
                # with per-row instance keys for row-level results
                ref = {
                    "fingerprint": _query_fingerprint(query),
                    "schema_ver": tbox_hash(self.tbox),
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

    # -- Rule evaluation -------------------------------------------------

    def evaluate_rule(
        self,
        rule: str,
        inputs: dict[str, Any],
        subjects: list[dict[str, Any]] | None = None,
        limit: int | None = None,
        cursor: str | None = None,
        include_evidence: bool = True,
        explain: bool = False,
    ) -> dict[str, Any]:
        """Evaluate one deterministic T-Box Rule through the Rule evaluator."""
        return self._rule_evaluator.evaluate(
            rule,
            inputs,
            subjects=subjects,
            limit=limit,
            cursor=cursor,
            include_evidence=include_evidence,
            explain=explain,
        )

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


def _query_fingerprint(query: dict) -> str:
    """Deterministic fingerprint of a query DSL (answer-grounding refs).

    Canonical JSON (sorted keys, compact separators) hashed with SHA-256,
    truncated for readability. Independent of ``include_refs`` so the same
    query carries the same fingerprint with or without refs.
    """
    canonical = json.dumps(
        to_jsonable_python(query), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
