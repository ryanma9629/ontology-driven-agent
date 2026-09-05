"""The transport-agnostic Oda service: one T-Box + the query/recall engines.

Both the REST and MCP transports call these methods; the SPEC §8 envelope
is applied at the transport layer (``oda.transport.rest.envelope``).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Literal, Mapping, Optional

import httpx
import sqlalchemy as sa
from pydantic_core import to_jsonable_python

from ..abox.actions.operations import ActionOperations, to_public_result
from ..abox.actions.contracts import ActionActor, InvokeActionRequest
from ..abox.actions.policy import ActionPolicy
from ..abox.actions.sql_provider import PostgresSqlActionProvider, SqlActionProvider
from ..abox.backends.base import (
    ABoxBackend,
    ABoxQueryDiagnostics,
    ABoxSchemaIntrospection,
    CompiledABoxQuery,
)
from ..abox.backends.relational import PostgresABoxBackend, PostgresABoxIntrospection
from ..abox.exploration import ExplorationOperations
from ..abox.modeled_sql.catalog import compile_semantic_catalog
from ..abox.modeled_sql.execute import ExecutedModeledQuery
from ..abox.modeled_sql.validate import ValidatedModeledQuery, parse_and_validate_modeled_sql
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
from .control_plane import ControlPlane, PostgresControlPlane
from .feedback import FeedbackOperations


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


def _modeled_sql_alias(model_name: str) -> str:
    """Return a deterministic alias based only on a public Model name."""
    return re.sub(r"(?<!^)(?=[A-Z])", "_", model_name).lower()


def _path_query_context(path: list[dict[str, Any]]) -> dict[str, Any]:
    """Render one public T-Box path as a reusable Modeled SQL join skeleton."""
    start = path[0]["from"]
    models = [start, *[hop["to"] for hop in path]]
    occurrences: dict[str, int] = {}
    node_aliases: list[str] = []
    for model in models:
        base = _modeled_sql_alias(model)
        occurrences[model] = occurrences.get(model, 0) + 1
        node_aliases.append(base if occurrences[model] == 1 else f"{base}_{occurrences[model]}")

    aliases = {
        model: alias
        for model, alias in zip(models, node_aliases)
        if occurrences[model] == 1
    }
    parts = [f"FROM {start} AS {node_aliases[0]}"]
    for index, hop in enumerate(path):
        target = hop["to"]
        source_alias = node_aliases[index]
        target_alias = node_aliases[index + 1]
        parts.append(
            f"JOIN {target} AS {target_alias} ON {source_alias}.{hop['link']} = {target_alias}"
        )
    context = {"from_and_joins": " ".join(parts), "aliases": aliases}
    if len(aliases) != len(models):
        context["path_aliases"] = [
            {"path_index": index, "model": model, "alias": alias}
            for index, (model, alias) in enumerate(zip(models, node_aliases))
        ]
    return context


def _root_measure_preaggregation_template(
    root_model: str,
    root_alias: str,
    path_context: Mapping[str, Any],
) -> str:
    """Return a public CTE scaffold for a root measure crossing a fan-out path."""
    from_and_joins = path_context["from_and_joins"]
    return (
        "WITH root_measures AS (\n"
        f"  SELECT {root_alias}.<root_key_property> AS root_key,\n"
        f"         {root_alias}.<root_measure_property> AS root_measure\n"
        f"  FROM {root_model} AS {root_alias}\n"
        "),\n"
        "path_groups AS (\n"
        f"  SELECT DISTINCT {root_alias}.<root_key_property> AS root_key,\n"
        "         <group_alias>.<group_property> AS group_value\n"
        f"  {from_and_joins}\n"
        "),\n"
        "totals AS (\n"
        "  SELECT path_groups.group_value AS group_value, SUM(root_measures.root_measure) AS metric\n"
        "  FROM root_measures AS root_measures\n"
        "  JOIN path_groups AS path_groups ON root_measures.root_key = path_groups.root_key\n"
        "  GROUP BY path_groups.group_value\n"
        ")\n"
        "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
        "FROM totals AS totals\n"
        "ORDER BY totals.metric DESC\n"
        "LIMIT 20"
    )


def _selected_link_path_context(
    catalog: Any,
    root_model: str,
    link_path: list[str] | None,
) -> dict[str, Any] | None:
    """Resolve a caller-selected public Link sequence without trusting SQL text."""
    if link_path is None:
        return None
    if not isinstance(link_path, list) or not link_path or any(not isinstance(link, str) or not link for link in link_path):
        raise OdaError(
            "validation_error",
            "link_path must be a non-empty ordered list of public Link names",
        )

    current_model = catalog.model(root_model).name
    hops: list[dict[str, str]] = []
    fanout_links: list[str] = []
    for link in link_path:
        navigation = catalog.navigation(current_model, link)
        target_model = navigation.target_model
        hop = {
            "from": current_model,
            "link": navigation.name,
            "to": target_model,
            "targets_per_source": navigation.targets_per_source or "unknown",
        }
        hops.append(hop)
        if navigation.targets_per_source in {"zero_or_many", "one_or_many"}:
            fanout_links.append(navigation.name)
        current_model = target_model

    context = {
        "links": list(link_path),
        "target_model": current_model,
        "hops": hops,
        **_path_query_context(hops),
    }
    if fanout_links:
        root_alias = _modeled_sql_alias(root_model)
        context["fanout"] = {
            "root_to_many_links": fanout_links,
            "root_measure_preaggregation_required_when": (
                f"when <measure_alias> is {root_alias}; pre-aggregate the root measure by a public root key before joining this path"
            ),
            "root_measure_preaggregation_template": _root_measure_preaggregation_template(
                root_model, root_alias, context
            ),
        }
    return context


_RECIPE_GUIDANCE: dict[str, tuple[str, tuple[str, ...]]] = {
    "row_lookup": (
        "Retrieve bounded rows by one or more public Properties.",
        ("Replace every <property> with a public Property from the root Model.",),
    ),
    "grouped_aggregate": (
        "Aggregate a numeric public measure by a public grouping Property.",
        (
            "Replace <measure_property> with a numeric public Property.",
            "After a to-many Link join, pre-aggregate the root grain in a CTE before aggregating a root measure.",
        ),
    ),
    "ranked_aggregate": (
        "Compute a grouped metric first, then rank the derived result.",
        (
            "Replace <measure_property> with a numeric public Property.",
            "Use a CTE before ranking when the metric crosses a to-many Link.",
        ),
    ),
    "exists": (
        "Keep root rows that have at least one related row meeting a condition.",
        ("Replace <link> with one public Link and <RelatedModel> with its declared target Model.",),
    ),
    "not_exists": (
        "Keep root rows that have no related row meeting a condition.",
        ("Replace <link> with one public Link and <RelatedModel> with its declared target Model.",),
    ),
}


def _modeled_sql_recipe_template(
    recipe: str,
    root_model: str,
    root_alias: str,
    path_context: Mapping[str, Any] | None = None,
) -> str:
    """Return one intentionally incomplete, public Modeled SQL authoring shape."""
    if path_context is not None:
        from_and_joins = path_context["from_and_joins"]
        aliases = path_context["aliases"]
        path_aliases = path_context.get("path_aliases")
        node_aliases = (
            [entry["alias"] for entry in path_aliases]
            if isinstance(path_aliases, list)
            else [aliases[path_context["hops"][0]["from"]], *[aliases[hop["to"]] for hop in path_context["hops"]]]
        )
        target_alias = node_aliases[-1]
        if recipe == "row_lookup":
            return (
                f"SELECT {target_alias}.<property> AS value\n"
                f"{from_and_joins}\n"
                f"WHERE {target_alias}.<filter_property> = :filter_value\n"
                "ORDER BY value\n"
                "LIMIT 20"
            )
        if recipe in {"grouped_aggregate", "ranked_aggregate"}:
            select = (
                "SELECT <group_alias>.<group_property> AS group_value,\n"
                "       SUM(<measure_alias>.<measure_property>) AS metric\n"
                f"{from_and_joins}\n"
                "GROUP BY <group_alias>.<group_property>"
            )
            if recipe == "grouped_aggregate":
                return f"{select}\nORDER BY metric DESC\nLIMIT 20"
            return (
                "WITH totals AS (\n"
                + "\n".join(f"  {line}" if line else line for line in select.splitlines())
                + "\n)\n"
                "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
                "FROM totals AS totals\n"
                "ORDER BY totals.metric DESC\n"
                "LIMIT 1"
            )
        exists = "NOT EXISTS" if recipe == "not_exists" else "EXISTS"
        hops = path_context["hops"]
        first_hop = hops[0]
        inner_parts = [
            f"FROM {first_hop['to']} AS {node_aliases[1]}",
            *[
                f"JOIN {hop['to']} AS {node_aliases[index + 1]} ON "
                f"{node_aliases[index]}.{hop['link']} = {node_aliases[index + 1]}"
                for index, hop in enumerate(hops[1:], 1)
            ],
        ]
        return (
            f"SELECT {root_alias}.<root_property> AS root_value\n"
            f"FROM {root_model} AS {root_alias}\n"
            f"WHERE {exists} (\n"
            "  SELECT 1\n"
            + "\n".join(f"  {part}" for part in inner_parts)
            + f"\n  WHERE {root_alias}.{first_hop['link']} = {node_aliases[1]}\n"
            + f"    AND {target_alias}.<filter_property> = :filter_value\n"
            ")\n"
            "LIMIT 20"
        )
    if recipe == "row_lookup":
        return (
            f"SELECT {root_alias}.<property> AS value\n"
            f"FROM {root_model} AS {root_alias}\n"
            f"WHERE {root_alias}.<filter_property> = :filter_value\n"
            f"ORDER BY {root_alias}.<property>\n"
            "LIMIT 20"
        )
    if recipe == "grouped_aggregate":
        return (
            f"SELECT {root_alias}.<group_property> AS group_value,\n"
            f"       SUM({root_alias}.<measure_property>) AS metric\n"
            f"FROM {root_model} AS {root_alias}\n"
            f"GROUP BY {root_alias}.<group_property>\n"
            "ORDER BY metric DESC\n"
            "LIMIT 20"
        )
    if recipe == "ranked_aggregate":
        return (
            "WITH totals AS (\n"
            f"  SELECT {root_alias}.<group_property> AS group_value,\n"
            f"         SUM({root_alias}.<measure_property>) AS metric\n"
            f"  FROM {root_model} AS {root_alias}\n"
            f"  GROUP BY {root_alias}.<group_property>\n"
            ")\n"
            "SELECT totals.group_value AS group_value, totals.metric AS metric\n"
            "FROM totals AS totals\n"
            "ORDER BY totals.metric DESC\n"
            "LIMIT 1"
        )
    exists = "NOT EXISTS" if recipe == "not_exists" else "EXISTS"
    return (
        f"SELECT {root_alias}.<root_property> AS root_value\n"
        f"FROM {root_model} AS {root_alias}\n"
        f"WHERE {exists} (\n"
        "  SELECT 1\n"
        "  FROM <RelatedModel> AS related\n"
        f"  WHERE {root_alias}.<link> = related\n"
        "    AND related.<filter_property> = :filter_value\n"
        ")\n"
        "LIMIT 20"
    )


def _recipe_evidence_requirements(recipe: str, root_model: str) -> list[dict[str, Any]]:
    """Describe evidence that should precede one query shape without planning it."""
    if recipe == "row_lookup":
        return [
            {
                "reason": "Inspect sample rows or declared values only when the filter value is uncertain.",
                "tool": "inspect_abox",
                "mode_options": ["sample", "values"],
                "concept": root_model,
                "property": "<filter_property>",
                "when": "when_filter_values_are_uncertain",
                "required": False,
            }
        ]
    if recipe in {"grouped_aggregate", "ranked_aggregate"}:
        return [
            {
                "reason": "Confirm the aggregate measure's range, null coverage, and data shape.",
                "tool": "inspect_abox",
                "mode": "stats",
                "concept": root_model,
                "property": "<measure_property>",
                "required": True,
            },
            {
                "reason": "Confirm the grouping property's coverage and cardinality.",
                "tool": "inspect_abox",
                "mode": "stats",
                "concept": root_model,
                "property": "<group_property>",
                "required": True,
            },
            {
                "reason": "Confirm the public Link path and root grain before aggregating across a related Model.",
                "tool": "find_entity_paths",
                "when": "when_using_related_model",
                "required": True,
            },
        ]
    return [
        {
            "reason": "Confirm the public Link and its declared target Model before writing the correlation.",
            "tool": "get_ontology_entity",
            "concept": root_model,
            "required": True,
        },
        {
            "reason": "Inspect the related filter Property before using a value whose shape is uncertain.",
            "tool": "inspect_abox",
            "mode": "stats",
            "concept": "<RelatedModel>",
            "property": "<filter_property>",
            "when": "when_related_filter_values_are_uncertain",
            "required": False,
        },
    ]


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
    ) -> None:
        self.tbox = tbox
        self.snapshot_hash = tbox_hash(tbox)
        self.semantic_catalog = compile_semantic_catalog(tbox, self.snapshot_hash)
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
            schema_ver=self.snapshot_hash,
            engine=self._engine,
            tenant=self._tenant,
            policy=self.action_policy,
            limits=self._config.actions,
            emit=self._emit,
            sql_provider=(
                sql_action_provider
                if sql_action_provider is not None
                else PostgresSqlActionProvider(engine) if query_backend is None else None
            ),
        )
        if http_adapters is None:
            from ..abox.actions.http import installed_http_adapters
            http_adapters = installed_http_adapters()
        self._actions.configure_http(
            client=http_client or httpx.Client(follow_redirects=False),
            secrets=http_secrets,
            adapters=http_adapters,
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
        http_adapters: Optional[dict] = None,
        config: Optional[OdaConfig] = None,
        action_actor: ActionActor | None = None,
        action_policy: ActionPolicy | None = None,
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
                    "payload": card.payload,
                    "score": card.score,
                }
                for card in result.cards
            ]
            self._emit(
                "find_ontology_entities", query=query, cards=cards, exact=result.exact_matches
            )
            return {
                "cards": cards, "exact_matches": result.exact_matches,
                "schema_ver": self.snapshot_hash,
            }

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
                    "query_context": _path_query_context(path),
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
    ) -> dict:
        """Return one supported authoring shape grounded in a public root Model."""
        if recipe not in _RECIPE_GUIDANCE:
            raise OdaError(
                "validation_error",
                "recipe must be one of row_lookup, grouped_aggregate, ranked_aggregate, exists, not_exists",
            )
        model = self.semantic_catalog.model(root_model)
        root_alias = _modeled_sql_alias(model.name)
        description, guidance = _RECIPE_GUIDANCE[recipe]
        path_context = _selected_link_path_context(self.semantic_catalog, model.name, link_path)
        result = {
            "recipe": recipe,
            "root_model": model.name,
            "description": description,
            "guidance": list(guidance),
            "query_context": self._exploration.query_context(model.name),
            "template": _modeled_sql_recipe_template(recipe, model.name, root_alias, path_context),
            "evidence_requirements": _recipe_evidence_requirements(recipe, model.name),
        }
        if path_context is not None:
            result["path_context"] = path_context
        return result

    # -- query ----------------------------------------------------------

    def _compile_modeled_sql(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        _exploration_token: object | None = None,
    ) -> tuple[ValidatedModeledQuery, CompiledABoxQuery]:
        """Compile caller text without database I/O; capability objects stay private."""
        values: Mapping[str, object] = {} if parameters is None else parameters
        try:
            validated = parse_and_validate_modeled_sql(
                sql,
                values,
                self.semantic_catalog,
                self._config.query,
                _allows_internal_exploration_keys=(
                    _exploration_token is self._exploration_query_token
                ),
                _reject_caller_internal_vocabulary=(
                    _exploration_token is not self._exploration_query_token
                ),
            )
        except OdaError as exc:
            exc.details = {"failure_stage": "semantic_validation", **(exc.details or {})}
            raise
        try:
            compiled = self._abox_backend.compile(validated, self.semantic_catalog)
        except OdaError as exc:
            exc.details = {"failure_stage": "physical_compilation", **(exc.details or {})}
            raise
        return validated, compiled

    def _physical_diagnostics(self, compiled: CompiledABoxQuery) -> str:
        """Return backend diagnostics only when that optional capability exists."""
        if isinstance(self._abox_backend, ABoxQueryDiagnostics):
            return self._abox_backend.diagnostic_sql(compiled) or ""
        return ""

    def _execute_modeled_sql(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
        *,
        _exploration_token: object | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery, Mapping[str, object]]:
        """Execute compiler-owned exploration through the same safety pipeline."""
        validated, compiled = self._compile_modeled_sql(
            sql, parameters, _exploration_token=_exploration_token,
        )
        result = self._abox_backend.execute(
            compiled,
            validated.bound_parameters,
            self._config.query,
        )
        return (
            validated.ast.sql(dialect="", pretty=False),
            self._physical_diagnostics(compiled),
            result,
            validated.bound_parameters,
        )

    def _execute_exploration_modeled_sql(
        self,
        sql: str,
        parameters: Mapping[str, object] | None = None,
    ) -> tuple[str, str, ExecutedModeledQuery]:
        """Run catalog-generated exploration SQL with its private capability."""
        canonical_sql, physical_sql, result, _ = self._execute_modeled_sql(
            sql,
            parameters,
            _exploration_token=self._exploration_query_token,
        )
        return canonical_sql, physical_sql, result

    def query(
        self,
        sql: str,
        parameters: dict[str, Any] | None = None,
        *,
        digest: bool = True,
        include_refs: bool = False,
        mode: Literal["execute", "validate"] = "execute",
        expected_schema_ver: str | None = None,
    ) -> dict:
        """Execute or statically validate one catalog-pinned Modeled SQL statement.

        The façade deliberately accepts only SQL text and separately bound values.
        Parsed, validated, and rewritten capability objects stay internal to this
        service so callers cannot bypass the semantic read profile.
        """
        if mode not in ("execute", "validate"):
            raise OdaError("validation_error", "query mode must be execute or validate")
        if expected_schema_ver is not None and expected_schema_ver != self.snapshot_hash:
            raise OdaError(
                "schema_version_mismatch",
                "The expected ontology version does not match the active catalog.",
                "Re-read the ontology and author the query against its current schema_ver.",
                {"failure_stage": "schema_precondition", "repair_class": "schema_mapping_required",
                 "schema_ver": self.snapshot_hash},
            )
        validated, compiled = self._compile_modeled_sql(sql, parameters)
        columns = [
            {"name": label, "type": validated.output_types[label]}
            for label in validated.output_labels
        ]
        if mode == "validate":
            return {
                "mode": "validate", "valid": True, "validation_scope": "static",
                "schema_ver": self.snapshot_hash, "columns": columns,
                "effective_limit": compiled.effective_limit,
            }
        bound_parameters = validated.bound_parameters
        canonical_sql = validated.ast.sql(dialect="", pretty=False)
        physical_sql = self._physical_diagnostics(compiled)
        result = self._abox_backend.execute(compiled, bound_parameters, self._config.query)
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
                "metadata": {
                    "schema_ver": self.snapshot_hash,
                    "columns": columns,
                    "effective_limit": compiled.effective_limit,
                    "truncation_reasons": list(result.truncation_reasons),
                    "reference_level": (
                        "none" if not include_refs else "row" if result.keys is not None else "query"
                    ),
                },
            }
            if include_refs:
                # answer-level attribution: query fingerprint + schema version,
                # with per-row instance keys for row-level results
                ref = {
                    "fingerprint": _query_fingerprint(canonical_sql, bound_parameters, self.snapshot_hash),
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

    def invoke_action(self, *, _actor: ActionActor | None = None, **arguments) -> dict:
        """The trusted actor is supplied by deployment/transport, never tool JSON."""
        request = InvokeActionRequest.model_validate(arguments)
        import json
        if len(json.dumps(request.model_dump(mode="json"), ensure_ascii=False).encode("utf-8")) > self._config.actions.max_input_bytes:
            raise OdaError("validation_error", "Action request exceeds its input budget")
        return self._actions.invoke(request, _actor or self.action_identity).model_dump(mode="json")

    def _require_action_reviewer(self, actor: ActionActor) -> None:
        if actor.tenant_id != self._tenant:
            raise OdaError("permission_denied", "Action tenant does not match this service")
        self.action_policy.require_review(actor, "Action invocations")

    def review_action_invocation(self, invocation_id, *, actor: ActionActor) -> dict:
        self._require_action_reviewer(actor)
        record = self._actions.store.get_for_review(actor.tenant_id, invocation_id)
        return {**to_public_result(record, mode="status").model_dump(mode="json"),
                "requester": record.actor.principal_id, "args": record.args}

    def list_action_invocations(self, *, actor: ActionActor, status=None, limit=100) -> list[dict]:
        self._require_action_reviewer(actor)
        records = self._actions.store.list_for_review(actor.tenant_id, status=status, limit=limit)
        return [{**to_public_result(record, mode="status").model_dump(mode="json"),
                 "requester": record.actor.principal_id, "args": record.args} for record in records]

    def decide_action_invocation(self, invocation_id, decision: str, *, actor: ActionActor) -> dict:
        self._require_action_reviewer(actor)
        record = self._actions.approvals.decide(actor, invocation_id, decision)
        return to_public_result(record, mode="status").model_dump(mode="json")

    def reconcile_http_actions(self, *, actor: ActionActor, now=None, limit: int = 100) -> dict[str, int]:
        """Trusted host/operations hook; never exposed through invoke_action."""
        if actor.tenant_id != self._tenant:
            raise OdaError("permission_denied", "Action tenant does not match this service")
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
