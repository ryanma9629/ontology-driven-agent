"""The transport-agnostic Oda service: one T-Box + the query/recall engines.

Both the REST and MCP transports call these methods; the SPEC §8 envelope
is applied at the transport layer (``oda.api.envelope``).
"""

from __future__ import annotations

import hashlib
import json
import os
import string
import threading
from typing import Any, Callable, Optional

import httpx
import sqlalchemy as sa

from .errors import OdaError
from .admission import AdmissionController
from .query.dsl import Query
from .query.executor import QueryExecutor
from .query.rewrite import build_query
from .recall import HashEmbedder, RecallIndex, tbox_hash
from .config import DEFAULT_CONFIG, OdaConfig
from .recall.embed import Embedder
from .query.rewrite import _JSONPATH_RE, _SIMPLE_IDENT_RE
from .tbox.loader import load_tbox
from .tbox.model import KeyDef, ObjectType, TBox


def _action_key_params(ot: ObjectType, key: Any) -> dict[str, Any]:
    """Bind an instance identity to a SQL action without losing key parts.

    Legacy actions retain their ``:id`` parameter.  For a v2 key, each
    identity Property is additionally exposed as ``:key_<property>``.  This
    lets an action on a composite-key Object Type bind its physical identity
    explicitly, while the complete ordered mapping remains the audit key.
    """
    parts = ot.key_parts
    is_v2_key = isinstance(ot.key, KeyDef)
    if len(parts) == 1:
        part = parts[0]
        if isinstance(key, dict):
            expected = {part}
            actual = set(key)
            if actual != expected:
                raise OdaError(
                    "validation_error",
                    f"key for {ot.description!r} must contain exactly {sorted(expected)!r}",
                )
            value = key[part]
        else:
            value = key
        params: dict[str, Any] = {"id": value}
        if is_v2_key:
            params[f"key_{part}"] = value
        return params

    if not isinstance(key, dict):
        raise OdaError(
            "validation_error",
            f"composite key for {ot.description!r} must be an object with parts {parts!r}",
        )
    expected = set(parts)
    actual = set(key)
    if actual != expected:
        raise OdaError(
            "validation_error",
            f"composite key for {ot.description!r} must contain exactly {parts!r}",
        )
    instance_key = {part: key[part] for part in parts}
    return {
        "id": instance_key,
        **{f"key_{part}": key[part] for part in parts},
    }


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
        self._action_tables_ready = False
        self._listener: Optional[Callable[[str, dict], None]] = None
        self._init_lock = threading.Lock()  # parallel tool calls share init paths
        self._http_client = http_client  # injectable (tests); None = own client
        self._http_secrets: dict = http_secrets or {}

    def set_listener(self, listener: Optional[Callable[[str, dict], None]]) -> None:
        """Attach a step listener (used by the demo agent's verbose mode)."""
        self._listener = listener

    def _emit(self, kind: str, **payload: Any) -> None:
        if self._listener is not None:
            self._listener(kind, payload)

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
        from .recall.factory import embedder_from_env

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
        """Check dependencies that must be available before serving tools.

        T-Box validation has already happened during construction. This method
        deliberately avoids recall indexing, schema drift scans, and provider
        calls so a readiness probe is cheap and side-effect free.
        """
        import time

        from .metrics import get_metrics

        checks = {"tbox": "failed", "database": "failed", "pgvector": "failed"}
        metrics = get_metrics()

        def record(check: str, operation) -> bool:
            start = time.perf_counter()
            try:
                operation()
            except Exception:
                ok = False
            else:
                ok = True
            metrics.inc("oda_readiness_checks_total", check=check, ok=str(ok).lower())
            metrics.observe(
                "oda_readiness_check_latency_seconds",
                time.perf_counter() - start,
                check=check,
            )
            checks[check] = "ok" if ok else "failed"
            return ok

        # Construction validates the T-Box; checking the loaded instance is
        # deliberately zero-I/O and keeps readiness probes side-effect free.
        record("tbox", lambda: self.tbox)
        connection = None

        def checkout_and_ping() -> None:
            nonlocal connection
            connection = self._engine.connect()
            connection.execute(sa.text("SELECT 1"))

        try:
            database_ready = record("database", checkout_and_ping)
            if database_ready and connection is not None:
                def check_pgvector() -> None:
                    vector_ready = connection.execute(
                        sa.text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
                    ).scalar_one()
                    if not vector_ready:
                        raise RuntimeError("pgvector extension unavailable")

                record("pgvector", check_pgvector)
            else:
                metrics.inc("oda_readiness_checks_total", check="pgvector", ok="false")
                metrics.observe("oda_readiness_check_latency_seconds", 0.0, check="pgvector")
        finally:
            if connection is not None:
                connection.close()
        return {"ok": all(value == "ok" for value in checks.values()), "checks": checks}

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
    ) -> dict:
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
        )
        from .metrics import get_metrics
        from .tracing import get_tracer

        metrics = get_metrics()
        metrics.inc("oda_recall_cards_total", value=len(result.cards), tool="recall_ontology")
        metrics.inc("oda_recall_exact_total", value=result.exact_matches, tool="recall_ontology")
        with get_tracer().start_as_current_span("service:recall") as span:
            span.set_attribute("cards", len(result.cards))
            span.set_attribute("exact_matches", result.exact_matches)
            cards = [
                {
                    "name": card.name,
                    "domain": card.domain,
                    "description": card.description,
                    "properties": card.properties,
                    "links": {
                        name: {"target": target, "cardinality": cardinality}
                        for name, (target, cardinality) in card.links.items()
                    },
                    "actions": card.actions,
                    "score": card.score,
                }
                for card in result.cards
            ]
            self._emit(
                "recall", query=query, cards=cards, exact=result.exact_matches
            )
            return {"cards": cards, "exact_matches": result.exact_matches}

    # -- plan_query (grounded query authoring) -------------------------

    def plan_query(self, intent: str, hints: Optional[dict] = None) -> dict:
        """Compile a natural-language intent (+ optional anchors) into 1-3
        validated candidate DSLs (SPEC §7: ``plan_query``).

        The model supplies the semantic intent and optional anchors
        (concepts / path / group_by / aggregate / filter / top_n /
        order_by); this layer resolves concept names, discovers the link
        path, validates property paths against the T-Box, and returns
        candidates that are guaranteed to parse (and usually execute).
        """
        from .plan import PlanHints
        from .query.dsl import AggregateSpec, Query
        from .query.rewrite import resolve_path

        parsed = PlanHints.model_validate(hints or {})

        # -- 1. resolve anchor concepts
        concepts = list(parsed.concepts)
        if not concepts:
            concepts = [c["name"] for c in self.recall(intent, top_k=3)["cards"]]
        for concept in concepts:
            if concept not in self.tbox.object_types:
                return {
                    "cannot_plan": {
                        "reason": f"unknown concept {concept!r}",
                        "suggestion": "call recall_ontology to find valid concept names",
                    }
                }
        if not concepts:
            return {
                "cannot_plan": {
                    "reason": "no concepts could be resolved from the intent",
                    "suggestion": "provide hints.concepts or rephrase the intent",
                }
            }
        select = concepts[0]

        # -- 2. resolve the link path
        if parsed.path:
            for concept in parsed.path:
                if concept not in self.tbox.object_types:
                    return {
                        "cannot_plan": {
                            "reason": f"unknown concept {concept!r} in path",
                            "suggestion": "call relate to find a valid path",
                        }
                    }
            path = list(parsed.path)
        elif len(concepts) >= 2:
            rel = self.relate(concepts[0], concepts[-1])
            path = rel["paths"][0]["concepts"] if rel["paths"] else [select]
        else:
            path = [select]

        # -- 3. validate property paths (aliases in order_by/top_n are exempt)
        aliases = {a.effective_alias for a in parsed.aggregate}
        paths_to_check = list(parsed.group_by) + [
            a.property_ for a in parsed.aggregate if a.property_ is not None
        ] + list(parsed.filter.keys())
        if parsed.top_n is not None:
            paths_to_check += parsed.top_n.partition_by
        invalid: list[str] = []
        for path_ref in paths_to_check:
            try:
                resolve_path(self.tbox, select, path_ref)
            except Exception:
                invalid.append(path_ref)
        for spec in parsed.order_by:
            if spec.property not in aliases:
                try:
                    resolve_path(self.tbox, select, spec.property)
                except Exception:
                    invalid.append(spec.property)
        if parsed.top_n is not None:
            for spec in parsed.top_n.order_by:
                if spec.property not in aliases:
                    try:
                        resolve_path(self.tbox, select, spec.property)
                    except Exception:
                        invalid.append(spec.property)
        if invalid:
            return {
                "cannot_plan": {
                    "reason": f"unresolvable property path(s): {sorted(invalid)}",
                    "suggestion": "use property_values or expand to find valid property paths",
                }
            }

        # -- 4. compile candidates
        aggregates = parsed.aggregate or [AggregateSpec(function="count")]
        base: dict[str, Any] = {"select": select, "limit": min(parsed.limit, 100)}
        if parsed.group_by:
            base["group_by"] = list(parsed.group_by)
        if parsed.filter:
            base["where"] = dict(parsed.filter)
        if parsed.top_n is not None:
            base["top_n"] = parsed.top_n.model_dump(by_alias=True, exclude_none=True)
        base["aggregate"] = [
            a.model_dump(by_alias=True, exclude_none=True) for a in aggregates
        ]

        candidates: list[dict] = []
        first = dict(base)
        if parsed.order_by:
            first["order_by"] = [o.model_dump() for o in parsed.order_by]
        finalized = self._finalize_candidate(first)
        if finalized is not None:
            candidates.append(finalized)

        if not parsed.order_by and (parsed.group_by or parsed.aggregate):
            second = dict(base)
            second["order_by"] = [
                {"property": aggregates[0].effective_alias, "direction": "desc"}
            ]
            finalized = self._finalize_candidate(second)
            if finalized is not None and finalized["dsl"] != candidates[0]["dsl"]:
                candidates.append(finalized)

        if not candidates:
            return {
                "cannot_plan": {
                    "reason": "could not form a valid query from the given hints",
                    "suggestion": "simplify the intent or provide fewer constraints",
                }
            }

        confidence = 0.9 if parsed.aggregate else 0.6
        if not parsed.path and len(concepts) >= 2:
            confidence = min(confidence, 0.7)
        rationale = (
            f"concepts={concepts}; path={path}; "
            f"measure={'+'.join(a.effective_alias for a in aggregates)}"
        )
        self._emit("plan_query", intent=intent, candidates=len(candidates))
        for candidate in candidates:
            candidate["confidence"] = confidence
            candidate["rationale"] = rationale
        return {"candidates": candidates}

    def _finalize_candidate(self, dsl: dict) -> Optional[dict]:
        """Validate a candidate DSL and return it in canonical dump form."""
        from .query.dsl import Query

        try:
            parsed = Query.model_validate(dsl)
        except Exception:
            return None
        return {"dsl": parsed.model_dump(exclude_none=True), "rationale": "", "confidence": 0.0}

    # -- verify (claim verification) -----------------------------------

    def verify(self, query: dict, claims: list[dict]) -> dict:
        """Re-run *query* and check each asserted claim against the result
        (SPEC §7: ``verify``). Claims are ``{path, op, value, tolerance?,
        where?}``; the semantics layer executes the query independently so
        the agent cannot verify against its own reading.
        """
        from .verify import Claim, compare

        parsed_claims = [Claim.model_validate(claim) for claim in claims]
        items = self.query(query, digest=False)["items"]

        results: list[dict] = []
        for claim in parsed_claims:
            target = self._match_item(items, claim.where)
            if target is None:
                results.append(
                    {
                        "path": claim.path,
                        "verdict": "unverifiable",
                        "claimed": claim.value,
                        "actual": None,
                        "reason": "no unambiguous matching row",
                    }
                )
                continue
            if claim.path not in target:
                results.append(
                    {
                        "path": claim.path,
                        "verdict": "unverifiable",
                        "claimed": claim.value,
                        "actual": None,
                        "reason": f"path {claim.path!r} not in result",
                    }
                )
                continue
            actual = target[claim.path]
            verdict, diff = compare(actual, claim.op, claim.value, claim.tolerance)
            entry = {
                "path": claim.path,
                "verdict": verdict,
                "claimed": claim.value,
                "actual": actual,
                "reason": f"{claim.op} {claim.value!r}",
            }
            if diff is not None:
                entry["diff"] = diff
            results.append(entry)

        all_true = all(r["verdict"] == "true" for r in results)
        self._emit("verify", claims=len(results), all_true=all_true)
        return {"claims": results, "all_true": all_true}

    def _match_item(self, items: list[dict], where: Optional[dict]) -> Optional[dict]:
        if where is None:
            return items[0] if len(items) == 1 else None
        matches = [
            item for item in items if all(item.get(k) == v for k, v in where.items())
        ]
        return matches[0] if len(matches) == 1 else None

    # -- sample --------------------------------------------------------

    def sample(self, concept: str, limit: Optional[int] = None) -> dict:
        if limit is None:
            limit = self._config.service.sample_limit
        """A few real instances of a concept (default projection), for a
        low-token peek at the data shape and values (SPEC §7: ``sample``).
        """
        from .query.dsl import Query
        from .query.rewrite import build_query

        if concept not in self.tbox.object_types:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        limit = max(1, min(limit, 20))
        compiled = build_query(self.tbox, Query(select=concept, limit=limit))
        result = self._executor.execute(compiled)
        self._emit(
            "sample", concept=concept, rows=len(result.items), items=result.items
        )
        return {"items": result.items}

    # -- exploration helpers ---------------------------------------------

    def property_lookup(self, property: str) -> dict:
        """Find every object type that declares a property with this name.

        A reverse index over the T-Box: given a field name, which concepts
        expose it (and as what type). Helps an agent answer "which concept
        has the `total` field?" without expanding concepts one by one.
        """
        concepts = []
        for name, ot in self.tbox.object_types.items():
            prop = ot.properties.get(property)
            if prop is not None:
                concepts.append(
                    {
                        "concept": name,
                        "domain": ot.domain,
                        "type": prop.type,
                        "description": prop.description,
                    }
                )
        return {"concepts": concepts}

    def list_concepts(self, domain: Optional[str] = None) -> dict:
        """All object types (optionally within one domain) with a one-liner."""
        concepts = []
        for name, ot in self.tbox.object_types.items():
            if domain is not None and ot.domain != domain:
                continue
            concepts.append(
                {
                    "name": name,
                    "domain": ot.domain,
                    "description": ot.description,
                }
            )
        return {"concepts": concepts}

    def column_stats(
        self, concept: str, property: Optional[str] = None
    ) -> dict:
        """Shape statistics for a concept's properties: row count, non-null,
        distinct, null_rate, and (for numeric) min/max/avg.

        With ``property`` given it returns the single column's stats; without,
        stats for every direct property plus the instance key.
        """
        from .query.rewrite import resolve_path

        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        key_parts = ot.key_parts

        if property is not None:
            if property not in ot.properties and property not in key_parts:
                raise OdaError(
                    "unknown_concept",
                    f"property {property!r} not found on object type {concept!r}",
                )
            resolved = [(property, resolve_path(self.tbox, concept, property))]
        else:
            # direct properties only (no dotted paths) plus the instance key
            direct_names = list(dict.fromkeys([*ot.properties, *key_parts]))
            resolved = [
                (name, resolve_path(self.tbox, concept, name))
                for name in direct_names
            ]

        # one aggregate query over the base table (+ each path's joins)
        selects = [sa.func.count(sa.literal_column("*")).label("__rows")]
        labels: list[tuple[str, str, bool]] = []  # (name, type, numeric)
        for name, path in resolved:
            expr = path.expr
            numeric = path.ptype in ("int", "float", "decimal")
            labels.append((name, path.ptype, numeric))
            selects.append(sa.func.count(expr).label(f"__nn_{len(labels)}"))
            selects.append(sa.func.count(sa.distinct(expr)).label(f"__di_{len(labels)}"))
            if numeric:
                selects.append(sa.func.min(expr).label(f"__min_{len(labels)}"))
                selects.append(sa.func.max(expr).label(f"__max_{len(labels)}"))
                selects.append(sa.func.avg(expr).label(f"__avg_{len(labels)}"))
            else:
                selects.append(
                    sa.func.min(sa.cast(expr, sa.String)).label(f"__min_{len(labels)}")
                )
                selects.append(
                    sa.func.max(sa.cast(expr, sa.String)).label(f"__max_{len(labels)}")
                )

        base = resolved[0][1].base_table
        stmt = sa.select(*selects).select_from(base)
        for target, condition in resolved[0][1].joins:
            stmt = stmt.join(target, condition)

        with self._engine.connect() as conn:
            row = conn.execute(stmt).one()

        rows = row[0]
        columns = []
        idx = 1
        for name, ptype, numeric in labels:
            non_null = row[idx]
            distinct = row[idx + 1]
            idx += 2
            col: dict = {
                "property": name,
                "type": ptype,
                "rows": rows,
                "non_null": non_null,
                "distinct": distinct,
                "null_rate": round((rows - non_null) / rows, 4) if rows else None,
            }
            if numeric:
                col["min"] = float(row[idx]) if row[idx] is not None else None
                col["max"] = float(row[idx + 1]) if row[idx + 1] is not None else None
                col["avg"] = float(row[idx + 2]) if row[idx + 2] is not None else None
                idx += 3
            else:
                col["min"] = row[idx]
                col["max"] = row[idx + 1]
                idx += 2
            columns.append(col)

        if property is not None:
            return {
                "concept": concept,
                "property": property,
                **columns[0],
            }
        return {"concept": concept, "rows": rows, "columns": columns}

    # -- property_values & expand --------------------------------------

    def property_values(self, concept: str, property: Optional[str] = None, limit: Optional[int] = None) -> dict:
        if limit is None:
            limit = self._config.service.property_values_limit
        """Distinct values of a property (with counts), or of all scalar
        properties when *property* is omitted (SPEC §7: ``property_values``).
        """
        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        if property is not None:
            values = self._values_for_path(concept, property, limit)
            self._emit(
                "property_values",
                concept=concept,
                property=property,
                values_count=len(values),
                values=values,
            )
            return {"values": values}
        result: dict[str, Any] = {}
        for pname, prop in ot.properties.items():
            if prop.type == "json":
                continue  # json values are not groupable
            source = prop.source or pname
            if not (_SIMPLE_IDENT_RE.match(source) or _JSONPATH_RE.match(source)):
                continue  # expression property — not enumerable
            result[pname] = self._values_for_path(concept, pname, limit)
        self._emit(
            "property_values",
            concept=concept,
            property=None,
            values_count=len(result),
        )
        return {"properties": result}

    def _values_for_path(self, concept: str, path: str, limit: int) -> list[dict]:
        import re

        from .query.rewrite import resolve_path

        resolved = resolve_path(self.tbox, concept, path)
        if resolved.ptype == "json":
            raise OdaError(
                "validation_error",
                f"cannot enumerate values of a json property {path!r}",
            )
        if resolved.source_form == "expression":
            raise OdaError(
                "validation_error",
                f"cannot enumerate values of an expression property {path!r}",
            )
        stmt: sa.Select = sa.select(
            resolved.expr.label("value"), sa.func.count().label("count")
        ).select_from(resolved.base_table)
        for target, condition in resolved.joins:
            stmt = stmt.join(target, condition)
        stmt = stmt.group_by(resolved.expr).order_by(sa.func.count().desc()).limit(limit)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [{"value": row[0], "count": row[1]} for row in rows]

    def _incoming_links(self, concept: str) -> list[dict]:
        """Links elsewhere in the T-Box that point at *concept* (reverse edges)."""
        incoming = []
        for name, ot in self.tbox.object_types.items():
            for link_name, link in ot.links.items():
                if link.target == concept:
                    incoming.append(
                        {"link": link_name, "from": name, "cardinality": link.cardinality}
                    )
        return incoming

    # -- relate (T-Box path search) ------------------------------------

    def relate(self, concept_a: str, concept_b: str) -> dict:
        from .relate import relate_paths, summarize

        rc = self._config.relate
        paths = relate_paths(
            self.tbox, concept_a, concept_b,
            max_depth=rc.max_path_depth, max_paths=rc.max_paths,
        )
        counts: dict[str, Any] = {}
        for path in paths:
            for hop in path:
                if hop["to"] not in counts:
                    counts[hop["to"]] = self._count_concept(hop["to"])
        result_paths = []
        for path in paths:
            concepts, summary = summarize(path)
            result_paths.append(
                {
                    "concepts": concepts,
                    "hops": [
                        {**hop, "count": counts[hop["to"]]} for hop in path
                    ],
                    "summary": summary,
                }
            )
        self._emit("relate", a=concept_a, b=concept_b, paths=len(result_paths))
        return {"paths": result_paths}

    def _count_concept(self, name: str) -> Optional[int]:
        """Row count of an object type's source table (None when uncountable)."""
        import re

        source = self.tbox.object_types[name].source
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?", source):
            return None
        try:
            with self._engine.connect() as conn:
                return conn.execute(
                    sa.text(f"SELECT count(*) FROM {source}")
                ).scalar_one()
        except Exception:
            return None

    # -- expand ---------------------------------------------------------

    def expand(self, concept: str) -> dict:
        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        self._emit("expand", concept=concept)
        return {
            "concept": {
                **ot.model_dump(),
                "name": concept,
                "incoming_links": self._incoming_links(concept),
                "row_count": self._count_concept(concept),
            }
        }

    # -- query ----------------------------------------------------------

    def query(
        self,
        query: dict,
        cursor: Optional[str] = None,
        digest: bool = True,
        include_refs: bool = False,
    ) -> dict:
        from .digest import build_digest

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
        from .metrics import get_metrics
        from .tracing import get_tracer

        get_metrics().inc(
            "oda_query_rows_total", value=len(result.items), tool="query_ontology"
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
            "query",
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

    # -- actions --------------------------------------------------------

    def _ensure_action_tables(self) -> None:
        if not self._action_tables_ready:
            with self._init_lock:
                if not self._action_tables_ready:
                    from . import actions

                    actions.ensure_tables(self._engine)
                    self._action_tables_ready = True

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
        from . import actions

        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OdaError("unknown_concept", f"unknown object type {concept!r}")
        action = ot.actions.get(action_name)
        if action is None:
            raise OdaError(
                "unknown_concept",
                f"action {action_name!r} not found on object type {concept!r}",
            )
        args = args or {}
        for pname, pdef in action.inputs.items():
            if pdef.required and pname not in args:
                raise OdaError(
                    "validation_error",
                    f"missing required input {pname!r} for action {action_name!r}",
                )
        params = {**_action_key_params(ot, key), **args}
        arg_hash = actions.args_hash(args)
        is_http = action.effect == "http"
        is_write = (action.http.write if is_http else action.sql.write)

        if dry_run:
            return self._dry_run_action(
                concept, action_name, action, params, arg_hash, args
            )

        self._ensure_action_tables()

        # -- approval gate (ADR-0006: write actions denied by default)
        if is_write and not self.allow_write_actions:
            if approval_id is None:
                pending = actions.find_pending_approval(
                    self._engine,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=key,
                    args_hash=arg_hash,
                )
                if pending is None:
                    approval_id = actions.create_approval(
                        self._engine,
                        tenant=self._tenant,
                        concept=concept,
                        action=action_name,
                        instance_key=key,
                        args=args,
                    )
                else:
                    approval_id = pending["id"]
                raise OdaError(
                    "action_needs_approval",
                    f"write action {action_name!r} requires approval",
                    hint="approve it (e.g. `oda approvals approve`) and retry with "
                    "the approval id",
                    details={"approval_id": approval_id},
                )
            approval = actions.get_approval(self._engine, approval_id)
            if approval is None:
                raise OdaError("not_found", f"unknown approval {approval_id!r}")
            if approval["status"] != "approved":
                raise OdaError(
                    "action_needs_approval",
                    f"approval {approval_id} is {approval['status']}, not approved",
                    details={"approval_id": approval_id},
                )
            if (
                approval["concept"] != concept
                or approval["action"] != action_name
                or approval["instance_key"] != str(key)
                or approval["args_hash"] != arg_hash
            ):
                raise OdaError(
                    "action_needs_approval",
                    f"approval {approval_id} does not match this invocation",
                    details={"approval_id": approval_id},
                )

        # -- idempotency (non-idempotent actions only)
        if not action.idempotent and idempotency_key:
            existing = actions.idempotency_get(self._engine, idempotency_key)
            if existing is not None:
                return existing

        if is_http:
            result = self._execute_http_action(
                concept, action_name, action.http, key, args, arg_hash,
                idempotency_key,
            )
        else:
            result = self._execute_action(
                concept, action_name, action.sql, params, arg_hash, idempotency_key
            )

        self._emit(
            "action",
            concept=concept,
            action=action_name,
            key=key,
            result={
                "rows": len(result.get("rows", [])),
                "rowcount": result.get("rowcount"),
            },
        )
        if not action.idempotent and idempotency_key:
            actions.idempotency_put(self._engine, idempotency_key, result)
        return result

    def _execute_action(
        self,
        concept: str,
        action_name: str,
        sql,
        params: dict,
        arg_hash: str,
        idempotency_key: Optional[str],
    ) -> dict:
        from . import actions

        statement = sql.statement or sql.procedure
        summary = {"rows": "0", "rowcount": "0"}

        if sql.write:
            # audit is mandatory for writes and atomic with the execution:
            # a failure is recorded, then re-raised after the commit
            error: Optional[Exception] = None
            result = None
            with self._engine.begin() as conn:
                audit_id = actions.audit_started(
                    conn,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=params["id"],
                    args_hash=arg_hash,
                    idempotency_key=idempotency_key,
                )
                try:
                    with conn.begin_nested():  # savepoint
                        executed = conn.execute(sa.text(statement), params)
                        if executed.returns_rows:
                            rows = [dict(zip(executed.keys(), row)) for row in executed.fetchall()]
                            result = {"rows": rows, "idempotency_key": idempotency_key}
                            summary["rows"] = str(len(rows))
                        else:
                            result = {
                                "rowcount": executed.rowcount,
                                "idempotency_key": idempotency_key,
                            }
                            summary["rowcount"] = str(executed.rowcount)
                    actions.audit_finish(conn, audit_id, "ok", _summary_line(summary))
                except Exception as exc:  # noqa: BLE001 — audit then re-raise
                    actions.audit_finish(
                        conn, audit_id, "error", f"{type(exc).__name__}"
                    )
                    error = exc
            if error is not None:
                raise error
            assert result is not None
            return result

        # reads: audit best-effort after execution
        with self._engine.connect() as conn:
            executed = conn.execute(sa.text(statement), params)
            if executed.returns_rows:
                rows = [dict(zip(executed.keys(), row)) for row in executed.fetchall()]
                result = {"rows": rows, "idempotency_key": idempotency_key}
                summary["rows"] = str(len(rows))
            else:
                result = {"rowcount": executed.rowcount, "idempotency_key": idempotency_key}
                summary["rowcount"] = str(executed.rowcount)
        actions.audit_best_effort(
            self._engine,
            tenant=self._tenant,
            concept=concept,
            action=action_name,
            instance_key=params["id"],
            args_hash=arg_hash,
            idempotency_key=idempotency_key,
            status="ok",
            detail=_summary_line(summary),
        )
        return result

    # -- dry-run preview -------------------------------------------------

    def _dry_run_action(
        self,
        concept: str,
        action_name: str,
        action,
        params: dict,
        arg_hash: str,
        args: dict,
    ) -> dict:
        """Preview an action without side effects.

        SQL writes run inside a transaction that is rolled back (exact row
        count / preview rows, zero side effects; sequence side effects
        cannot be rolled back). Reads execute directly (no side effects).
        HTTP actions return the request that would be sent, without
        sending it. Dry runs never create approvals or audit rows.
        """
        if action.effect == "http":
            http = action.http
            headers = dict(http.headers or {})
            if http.auth is not None:
                headers[http.auth.header] = "<redacted>"
            return {
                "dry_run": True,
                "would_change": http.write,
                "request": {
                    "method": http.method.upper(),
                    "url": http.url,
                    "headers": headers,
                    "body": _render_body(http.body_template, args),
                },
            }
        sql = action.sql
        if not sql.write:
            return {
                "dry_run": True,
                "would_change": False,
                "note": "read action: preview equals execution (no side effects)",
            }
        statement = sql.statement or sql.procedure
        preview_rows: list = []
        summary = {"rows": "0", "rowcount": "0"}
        with self._engine.connect() as conn:
            trans = conn.begin()
            try:
                executed = conn.execute(sa.text(statement), params)
                if executed.returns_rows:
                    rows = [dict(zip(executed.keys(), row)) for row in executed.fetchall()]
                    preview_rows = rows[:5]
                    summary["rows"] = str(len(rows))
                else:
                    summary["rowcount"] = str(executed.rowcount)
            finally:
                trans.rollback()
        return {
            "dry_run": True,
            "would_change": True,
            "rowcount": int(summary["rowcount"]),
            "preview_rows": preview_rows,
            "summary": summary,
        }

    # -- http actions ----------------------------------------------------

    def _execute_http_action(
        self,
        concept: str,
        action_name: str,
        http,
        key: Any,
        args: dict,
        arg_hash: str,
        idempotency_key: Optional[str],
    ) -> dict:
        from . import actions

        url = http.url
        method = http.method.upper()
        headers = dict(http.headers or {})
        if http.auth is not None:
            headers[http.auth.header] = self._http_secret(http.auth)
        body = _render_body(http.body_template, args)

        owns_client = self._http_client is None
        client = self._http_client or httpx.Client(timeout=http.timeout)
        try:
            try:
                response = client.request(method, url, json=body, headers=headers)
            except httpx.HTTPError as exc:
                actions.audit_best_effort(
                    self._engine,
                    tenant=self._tenant,
                    concept=concept,
                    action=action_name,
                    instance_key=key,
                    args_hash=arg_hash,
                    idempotency_key=idempotency_key,
                    status="error",
                    detail=f"{method} {url} -> {type(exc).__name__}",
                )
                raise OdaError(
                    "http_error",
                    f"http action {action_name!r} failed: {type(exc).__name__}",
                    hint="check the action url, the endpoint, and the network",
                ) from exc
        finally:
            if owns_client:
                client.close()

        detail = f"{method} {url} -> {response.status_code}"
        actions.audit_best_effort(
            self._engine,
            tenant=self._tenant,
            concept=concept,
            action=action_name,
            instance_key=key,
            args_hash=arg_hash,
            idempotency_key=idempotency_key,
            status="ok" if response.status_code < 400 else "error",
            detail=detail,
        )
        if response.status_code >= 400:
            raise OdaError(
                "http_error",
                f"http action {action_name!r} returned {response.status_code}",
                hint=f"endpoint responded {response.status_code} for {method} {url}",
            )
        try:
            data = response.json()
        except ValueError:
            data = response.text
        return {
            "status": response.status_code,
            "body": data,
            "idempotency_key": idempotency_key,
        }

    def _http_secret(self, auth) -> str:
        """The auth header value: tenant-configured secret, env fallback."""
        configured = self._http_secrets.get(auth.header)
        if configured:
            return configured
        env = os.environ.get("ODA_HTTP_TOKEN")
        if env:
            return env
        raise OdaError(
            "validation_error",
            f"no secret configured for http header {auth.header!r}",
            hint="set it in tenants.yaml http_secrets or ODA_HTTP_TOKEN",
        )

    def list_approvals(self, status: Optional[str] = None) -> list[dict]:
        from . import actions

        self._ensure_action_tables()
        return actions.list_approvals(self._engine, status=status)

    def approve_approval(self, approval_id: int) -> dict:
        from . import actions

        self._ensure_action_tables()
        if not actions.set_approval_status(self._engine, approval_id, "approved"):
            raise OdaError("not_found", f"no pending approval {approval_id!r}")
        return {"approval_id": approval_id, "status": "approved"}

    def deny_approval(self, approval_id: int) -> dict:
        from . import actions

        self._ensure_action_tables()
        if not actions.set_approval_status(self._engine, approval_id, "denied"):
            raise OdaError("not_found", f"no pending approval {approval_id!r}")
        return {"approval_id": approval_id, "status": "denied"}

    # -- feedback (SPEC §13: recall quality loop) -----------------------

    def recall_feedback(self, query: str, concept: str, liked: bool) -> dict:
        from . import feedback

        feedback_id = feedback.record(
            self._engine,
            tenant=self._tenant,
            snapshot_hash=self.snapshot_hash,
            query=query,
            concept=concept,
            liked=liked,
        )
        return {"feedback_id": feedback_id}

    def feedback_report(self, min_downvotes: Optional[int] = None) -> dict:
        if min_downvotes is None:
            min_downvotes = self._config.service.feedback_min_downvotes
        from . import feedback

        return {
            "suggestions": feedback.report(self._engine, min_downvotes=min_downvotes)
        }

    def record_question(
        self, question: str, succeeded: bool, attempts: Optional[list] = None
    ) -> dict:
        from . import feedback

        feedback_id = feedback.record_question(
            self._engine,
            tenant=self._tenant,
            snapshot_hash=self.snapshot_hash,
            question=question,
            succeeded=succeeded,
            attempts=attempts,
        )
        return {"feedback_id": feedback_id}

    def question_feedback_report(self, min_failures: Optional[int] = None) -> dict:
        if min_failures is None:
            min_failures = self._config.service.question_min_failures
        from . import feedback

        return {"failed_questions": feedback.question_report(self._engine, min_failures=min_failures)}

    def error_report(self, min_failures: Optional[int] = None) -> dict:
        if min_failures is None:
            min_failures = self._config.service.error_min_failures
        """Dominant failure modes (tool x error_code) from failed questions."""
        from . import feedback

        return {"error_modes": feedback.error_report(self._engine, min_failures=min_failures)}

    # -- domains --------------------------------------------------------

    def domains(self) -> dict:
        return {
            "domains": [
                {"name": name, "description": description}
                for name, description in self.tbox.domains.items()
            ]
        }


def _summary_line(summary: dict) -> str:
    if summary["rows"] != "0":
        return f"rows={summary['rows']}"
    return f"rowcount={summary['rowcount']}"


def _render_body(template: Optional[str], args: dict) -> Any:
    """Render an HTTP request body from a ``$placeholder`` template.

    Missing placeholders are left as-is (``safe_substitute``); without a
    template the action's ``args`` are sent as the JSON body.
    """
    if template is None:
        return args
    return string.Template(template).safe_substitute(
        {k: str(v) for k, v in args.items()}
    )


def _query_fingerprint(query: dict) -> str:
    """Deterministic fingerprint of a query DSL (answer-grounding refs).

    Canonical JSON (sorted keys, compact separators) hashed with SHA-256,
    truncated for readability. Independent of ``include_refs`` so the same
    query carries the same fingerprint with or without refs.
    """
    canonical = json.dumps(
        query, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
