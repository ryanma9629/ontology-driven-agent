"""The transport-agnostic Oda service: one T-Box + the query/recall engines.

Both the REST and MCP transports call these methods; the SPEC §8 envelope
is applied at the transport layer (``oda.transport.rest.envelope``).
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Literal, Optional

import httpx
import sqlalchemy as sa
from ..abox.actions.operations import ActionInvocationOperations
from ..abox.actions.contracts import ActionActor, InvokeActionRequest
from ..abox.actions.policy import ActionPolicy
from ..abox.actions.sql_provider import PostgresSqlActionProvider, SqlActionProvider
from ..abox.actions.store import InvocationStore
from ..abox.backends.base import (
    ABoxBackend,
    ABoxSchemaIntrospection,
)
from ..abox.backends.relational import PostgresABoxBackend, PostgresABoxIntrospection
from ..abox.exploration import ExplorationOperations
from ..abox.modeled_sql.authoring import ModeledSqlAuthoring
from ..abox.modeled_sql.catalog import compile_semantic_catalog
from ..abox.modeled_sql.operations import ModeledQueryOperations
from ..context.recall import HashEmbedder, RecallIndex, tbox_hash
from ..context.recall.embed import Embedder
from ..context.recall.operations import RecallOperations
from ..context.relate import relate_paths, summarize
from ..context.recall.index import OntologyKind
from ..errors import OdaError
from ..rules.introspection import RuleIntrospection
from ..runtime.config import DEFAULT_CONFIG, OdaConfig
from ..tbox.loader import load_tbox
from ..tbox.model import TBox
from .admission import AdmissionController
from .control_plane import ControlPlane, PostgresControlPlane
from .feedback import FeedbackOperations

class OdaService:
    """Owns one T-Box, its A-Box query backend, and the control-plane services."""

    def __init__(
        self,
        tbox: TBox,
        engine: sa.Engine,
        allow_write_actions: bool = False,
        embedder: Optional[Embedder] = None,
        tenant: str = "default",
        http_client: Optional[httpx.Client] = None,
        http_secrets: Optional[dict] = None,
        http_adapters: Optional[dict] = None,
        config: Optional[OdaConfig] = None,
        action_actor: ActionActor | None = None,
        action_policy: ActionPolicy | None = None,
        query_backend: ABoxBackend | None = None,
        control_plane: ControlPlane | None = None,
        abox_introspection: ABoxSchemaIntrospection | None = None,
        sql_action_provider: SqlActionProvider | None = None,
        require_employee_for_writes: bool = True,
    ) -> None:
        self.tbox = tbox
        self.snapshot_hash = tbox_hash(tbox)
        self.semantic_catalog = compile_semantic_catalog(tbox, self.snapshot_hash)
        self._authoring = ModeledSqlAuthoring(self.semantic_catalog)
        if allow_write_actions:
            raise ValueError("allow_write_actions is retired; configure explicit Action mode grants and preauthorization")
        self._tenant = tenant
        self._control_plane = control_plane or PostgresControlPlane(engine)
        self._engine = self._control_plane.engine
        self._config = config or DEFAULT_CONFIG
        self.action_identity = action_actor or ActionActor(tenant, self._config.actions.principal_id or f"service:{tenant}")
        if self.action_identity.tenant_id != tenant:
            raise ValueError("Action identity must belong to this tenant")
        self.action_policy = action_policy or ActionPolicy(
            {self.action_identity.principal_id: self._config.actions.grants},
            preauthorized={self.action_identity.principal_id: self._config.actions.preauthorized},
            reconcilers=self._config.actions.reconcilers,
            validity_periods=self._config.actions.validity_periods,
        )
        self._admission = AdmissionController(self._config.rate_limit)
        rc = self._config.recall
        self._abox_backend: ABoxBackend = query_backend or PostgresABoxBackend(engine)
        if abox_introspection is not None:
            self._abox_introspection: ABoxSchemaIntrospection | None = abox_introspection
        elif isinstance(self._abox_backend, ABoxSchemaIntrospection):
            self._abox_introspection = self._abox_backend
        elif query_backend is None:
            self._abox_introspection = PostgresABoxIntrospection(engine)
        else:
            self._abox_introspection = None
        self._recall = RecallIndex(
            engine,
            embedder or HashEmbedder(),
            threshold=rc.threshold,
            token_budget=rc.token_budget,
            hard_cap=rc.hard_cap,
            top_k=rc.top_k,
        )
        self._recall_operations = RecallOperations(
            tbox=self.tbox,
            snapshot_hash=self.snapshot_hash,
            index=self._recall,
            config=rc,
            emit=self._emit,
        )
        self._listener: Optional[Callable[[str, dict], None]] = None
        self._scoped_listener: ContextVar[Optional[Callable[[str, dict], None]]] = (
            ContextVar("oda_scoped_listener", default=None)
        )
        self._queries = ModeledQueryOperations(
            catalog=self.semantic_catalog,
            backend=self._abox_backend,
            config=self._config,
            snapshot_hash=self.snapshot_hash,
            emit=self._emit,
        )
        self._exploration = ExplorationOperations(
            tbox=self.tbox,
            catalog=self.semantic_catalog,
            authoring=self._authoring,
            query_modeled_sql=self._queries._execute_exploration,
            config=self._config,
            emit=self._emit,
        )
        self._introspection = RuleIntrospection(self.tbox)
        if http_adapters is None:
            from ..abox.actions.http import installed_http_adapters

            http_adapters = installed_http_adapters()
        action_store = InvocationStore(self._engine)
        self._actions = ActionInvocationOperations(
            tbox=self.tbox,
            schema_ver=self.snapshot_hash,
            tenant=self._tenant,
            store=action_store,
            policy=self.action_policy,
            limits=self._config.actions,
            emit=self._emit,
            sql_provider=sql_action_provider,
            http_client=http_client or httpx.Client(follow_redirects=False),
            http_secrets=http_secrets,
            http_adapters=http_adapters,
            require_employee_for_writes=require_employee_for_writes,
        )
        if sql_action_provider is None and query_backend is None:
            action_limits = self._config.actions
            self._actions.configure_sql_provider(
                PostgresSqlActionProvider(
                    self._engine,
                    store=action_store,
                    policy=self.action_policy,
                    resolve_current=self._actions.resolve,
                    statement_timeout_ms=action_limits.statement_timeout_ms,
                    lock_timeout_ms=action_limits.lock_timeout_ms,
                    max_affected_rows=action_limits.max_affected_rows,
                    max_output_bytes=action_limits.max_output_bytes,
                )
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

    @property
    def requires_employee_for_writes(self) -> bool:
        return self._actions.require_employee_for_writes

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
        http_adapters: Optional[dict] = None,
        config: Optional[OdaConfig] = None,
        action_actor: ActionActor | None = None,
        action_policy: ActionPolicy | None = None,
        require_employee_for_writes: bool = True,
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
            http_adapters=http_adapters,
            config=config,
            action_actor=action_actor,
            action_policy=action_policy,
            require_employee_for_writes=require_employee_for_writes,
        )

    def admit_tool(self, tool: str, *, mode: str | None = None):
        """Acquire the per-tenant transport admission lease for one tool call."""
        return self._admission.admit(tool, mode=mode)

    def readiness(self) -> dict:
        """Check dependencies that must be available before serving tools."""
        return self._control_plane.readiness(self.tbox)

    def profile_abox_schema(self, **options: object) -> dict:
        """Profile the configured A-Box through its inspection capability."""
        if self._abox_introspection is None:
            raise OdaError(
                "unsupported_capability",
                "the configured A-Box backend does not support schema profiling",
            )
        return self._abox_introspection.profile_schema(**options)

    # -- recall ---------------------------------------------------------

    def ensure_recall_indexed(self) -> None:
        """Build this service's T-Box recall index when it is first needed."""
        self._recall_operations.ensure_indexed()

    def recall(
        self,
        query: str,
        top_k: Optional[int] = None,
        domain: Optional[str] = None,
        threshold: Optional[float] = None,
        token_budget: Optional[int] = None,
        kinds: Optional[list[str]] = None,
    ) -> dict:
        return self._recall_operations.recall(
            query, top_k, domain, threshold, token_budget, kinds
        )

    def evaluate_recall(
        self,
        golden: list[dict],
        *,
        k: int = 3,
        threshold: float | None = None,
    ):
        """Evaluate golden recall queries against this service's T-Box snapshot."""
        return self._recall_operations.evaluate(golden, k=k, threshold=threshold)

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
                    "query_context": self._authoring.path_context(path),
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
            result = self._introspection.expand_rule(resolved.name, self.snapshot_hash)
        else:
            result = self._exploration.expand(resolved.name)
            result["concept"]["kind"] = "object_type"
        result["schema_ver"] = self.snapshot_hash
        return result

    def modeled_sql_recipe(
        self,
        recipe: str,
        root_model: str,
        link_path: list[str] | None = None,
        evidence_plan: dict[str, Any] | None = None,
    ) -> dict:
        """Return one supported authoring shape grounded in a public root Model."""
        result = self._authoring.recipe(recipe, root_model, link_path)
        return {**result, "evidence_plan": evidence_plan} if evidence_plan is not None else result

    # -- query ----------------------------------------------------------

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
        _actor: ActionActor | None = None,
    ) -> dict:
        """Execute or statically validate one catalog-pinned Modeled SQL statement."""
        return self._queries.query(
            sql,
            parameters,
            digest=digest,
            include_refs=include_refs,
            mode=mode,
            expected_schema_ver=expected_schema_ver,
            preflight_id=preflight_id,
            principal=(_actor or self.action_identity).principal_id,
        )

    # -- actions --------------------------------------------------------

    def invoke_action(self, *, _actor: ActionActor | None = None, **arguments) -> dict:
        """The trusted actor is supplied by deployment/transport, never tool JSON."""
        request = InvokeActionRequest.model_validate(arguments)
        return self._invoke_action_request(request, _actor or self.action_identity)

    def invoke_public_action(self, *, _actor: ActionActor | None = None, **arguments) -> dict:
        """Apply the employee-write boundary used by Agent-facing transports."""
        request = InvokeActionRequest.model_validate(arguments)
        actor = _actor or self.action_identity
        self._actions.require_public_write_identity(request, actor)
        return self._invoke_action_request(request, actor)

    def _invoke_action_request(self, request: InvokeActionRequest, actor: ActionActor) -> dict:
        import json
        if len(json.dumps(request.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")) > self._config.actions.max_input_bytes:
            raise OdaError("validation_error", "Action request exceeds its input budget")
        return self._actions.invoke(request, actor).model_dump(mode="json")

    def owned_action_id(self, invocation_id, *, actor: ActionActor) -> str:
        """Resolve an employee-owned Invocation for trusted transport authorization."""
        return self._actions.owned_action_id(actor, invocation_id)

    def review_action_invocation(self, invocation_id, *, actor: ActionActor) -> dict:
        return self._actions.review(actor, invocation_id)

    def protected_review_action_id(self, invocation_id, *, actor: ActionActor) -> str:
        return self._actions.protected_review_action_id(actor, invocation_id)

    def list_action_invocations(self, *, actor: ActionActor, status=None, limit=100) -> list[dict]:
        return self._actions.list_for_review(actor, status=status, limit=limit)

    def decide_action_invocation(self, invocation_id, decision: str, *, actor: ActionActor) -> dict:
        return self._actions.decide(actor, invocation_id, decision)

    def reconcile_http_actions(self, *, actor: ActionActor, now=None, limit: int = 100) -> dict[str, int]:
        """Trusted host/operations hook; never exposed through invoke_action."""
        return self._actions.reconcile_http(actor, now=now, limit=limit)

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
