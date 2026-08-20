"""The transport-agnostic Ontoda service: one T-Box + the query/recall engines.

Both the REST and MCP transports call these methods; the SPEC §8 envelope
is applied at the transport layer (``ontoda.api.envelope``).
"""

from __future__ import annotations

from typing import Any, Callable, Optional

import sqlalchemy as sa

from .errors import OntodaError
from .query.dsl import Query
from .query.executor import QueryExecutor
from .query.rewrite import build_query
from .recall import HashEmbedder, RecallIndex, tbox_hash
from .recall.embed import Embedder
from .query.rewrite import _JSONPATH_RE, _SIMPLE_IDENT_RE
from .tbox.loader import load_tbox
from .tbox.model import TBox


class OntodaService:
    """Owns the T-Box, the PostgreSQL engine, and the query/recall engines."""

    def __init__(
        self,
        tbox: TBox,
        engine: sa.Engine,
        allow_write_actions: bool = False,
        embedder: Optional[Embedder] = None,
        tenant: str = "default",
    ) -> None:
        self.tbox = tbox
        self.snapshot_hash = tbox_hash(tbox)
        self.allow_write_actions = allow_write_actions
        self._tenant = tenant
        self._engine = engine
        self._executor = QueryExecutor(engine)
        self._recall = RecallIndex(engine, embedder or HashEmbedder())
        self._indexed = False
        self._action_tables_ready = False
        self._listener: Optional[Callable[[str, dict], None]] = None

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
        statement_timeout_ms: int = 5000,
        tenant: str = "default",
    ) -> "OntodaService":
        """Build a service from a T-Box file and a SQLAlchemy DSN.

        The embedder comes from ``embedder`` when given, otherwise from
        the environment (see ``recall.embedder_from_env``). The statement
        timeout (SPEC §9, default 5000 ms) is applied per connection.
        """
        from .recall.factory import embedder_from_env

        tbox = load_tbox(tbox_path)
        engine = sa.create_engine(
            dsn,
            connect_args={"options": f"-c statement_timeout={statement_timeout_ms}"},
        )
        return cls(
            tbox,
            engine,
            allow_write_actions=allow_write_actions,
            embedder=embedder if embedder is not None else embedder_from_env(),
            tenant=tenant,
        )

    # -- recall ---------------------------------------------------------

    def _ensure_indexed(self) -> None:
        if not self._indexed:
            self._recall.index_tbox(self.tbox, self.snapshot_hash)
            self._indexed = True

    def recall(
        self,
        query: str,
        top_k: int = 8,
        domain: Optional[str] = None,
        threshold: float = 0.4,
        token_budget: int = 2000,
    ) -> dict:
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
        metrics.inc("ontoda_recall_cards_total", value=len(result.cards), tool="recall_ontology")
        metrics.inc("ontoda_recall_exact_total", value=result.exact_matches, tool="recall_ontology")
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

    # -- sample --------------------------------------------------------

    def sample(self, concept: str, limit: int = 5) -> dict:
        """A few real instances of a concept (default projection), for a
        low-token peek at the data shape and values (SPEC §7: ``sample``).
        """
        from .query.dsl import Query
        from .query.rewrite import build_query

        if concept not in self.tbox.object_types:
            raise OntodaError("unknown_concept", f"unknown object type {concept!r}")
        limit = max(1, min(limit, 20))
        compiled = build_query(self.tbox, Query(select=concept, limit=limit))
        result = self._executor.execute(compiled)
        self._emit(
            "sample", concept=concept, rows=len(result.items), items=result.items
        )
        return {"items": result.items}

    # -- property_values & expand --------------------------------------

    def property_values(self, concept: str, property: Optional[str] = None, limit: int = 50) -> dict:
        """Distinct values of a property (with counts), or of all scalar
        properties when *property* is omitted (SPEC §7: ``property_values``).
        """
        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OntodaError("unknown_concept", f"unknown object type {concept!r}")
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
            raise OntodaError(
                "validation_error",
                f"cannot enumerate values of a json property {path!r}",
            )
        if resolved.source_form == "expression":
            raise OntodaError(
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

        paths = relate_paths(self.tbox, concept_a, concept_b)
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
            raise OntodaError("unknown_concept", f"unknown object type {concept!r}")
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

    def query(self, query: dict, cursor: Optional[str] = None) -> dict:
        parsed = Query.model_validate(query)
        compiled = build_query(self.tbox, parsed)
        result = self._executor.execute(compiled, cursor=cursor)
        from .metrics import get_metrics
        from .tracing import get_tracer

        get_metrics().inc(
            "ontoda_query_rows_total", value=len(result.items), tool="query_ontology"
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
            return {
                "items": result.items,
                "truncated": result.truncated,
                "next_cursor": result.next_cursor,
            }

    # -- actions --------------------------------------------------------

    def _ensure_action_tables(self) -> None:
        from . import actions

        if not self._action_tables_ready:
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
    ) -> dict:
        from . import actions

        ot = self.tbox.object_types.get(concept)
        if ot is None:
            raise OntodaError("unknown_concept", f"unknown object type {concept!r}")
        action = ot.actions.get(action_name)
        if action is None:
            raise OntodaError(
                "unknown_concept",
                f"action {action_name!r} not found on object type {concept!r}",
            )
        args = args or {}
        if action.effect == "http":
            raise OntodaError(
                "validation_error",
                f"http action {action_name!r} is not implemented in v1",
                hint="only sql actions execute; http actions are interface-only",
            )
        sql = action.sql
        for pname, pdef in action.inputs.items():
            if pdef.required and pname not in args:
                raise OntodaError(
                    "validation_error",
                    f"missing required input {pname!r} for action {action_name!r}",
                )
        params: dict = {"id": key, **args}
        arg_hash = actions.args_hash(args)

        self._ensure_action_tables()

        # -- approval gate (ADR-0006: write actions denied by default)
        if sql.write and not self.allow_write_actions:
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
                raise OntodaError(
                    "action_needs_approval",
                    f"write action {action_name!r} requires approval",
                    hint="approve it (e.g. `ontoda approvals approve`) and retry with "
                    "the approval id",
                    details={"approval_id": approval_id},
                )
            approval = actions.get_approval(self._engine, approval_id)
            if approval is None:
                raise OntodaError("not_found", f"unknown approval {approval_id!r}")
            if approval["status"] != "approved":
                raise OntodaError(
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
                raise OntodaError(
                    "action_needs_approval",
                    f"approval {approval_id} does not match this invocation",
                    details={"approval_id": approval_id},
                )

        # -- idempotency (non-idempotent actions only)
        if not action.idempotent and idempotency_key:
            existing = actions.idempotency_get(self._engine, idempotency_key)
            if existing is not None:
                return existing

        result = self._execute_action(
            concept, action_name, sql, params, arg_hash, idempotency_key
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

    def list_approvals(self, status: Optional[str] = None) -> list[dict]:
        from . import actions

        self._ensure_action_tables()
        return actions.list_approvals(self._engine, status=status)

    def approve_approval(self, approval_id: int) -> dict:
        from . import actions

        self._ensure_action_tables()
        if not actions.set_approval_status(self._engine, approval_id, "approved"):
            raise OntodaError("not_found", f"no pending approval {approval_id!r}")
        return {"approval_id": approval_id, "status": "approved"}

    def deny_approval(self, approval_id: int) -> dict:
        from . import actions

        self._ensure_action_tables()
        if not actions.set_approval_status(self._engine, approval_id, "denied"):
            raise OntodaError("not_found", f"no pending approval {approval_id!r}")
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

    def feedback_report(self, min_downvotes: int = 1) -> dict:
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

    def question_feedback_report(self, min_failures: int = 2) -> dict:
        from . import feedback

        return {"failed_questions": feedback.question_report(self._engine, min_failures=min_failures)}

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
