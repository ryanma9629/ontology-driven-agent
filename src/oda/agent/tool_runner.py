"""Tool execution loop for the reference Oda agent."""

from __future__ import annotations

import concurrent.futures
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from pydantic import ValidationError
import sqlglot
from sqlglot import errors as sqlglot_errors
from sqlglot.optimizer.scope import Scope, traverse_scope

from ..abox.modeled_sql.catalog import SemanticCatalog
from ..application.service import OdaService
from ..errors import OdaError, error_payload, repair_hint
from ..query_diagnostics import (
    ANALYTICAL_QUERY_RECOVERY_CLASSES,
    REPAIR_DIRECTIVES as _REPAIR_DIRECTIVES,
    repair_requirements,
)
from ..runtime.config import DEFAULT_CONFIG
from ..transport.tool_arguments import normalize_tool_arguments
from .chat import ChatClient
from .prompts import AGENT_TOOL_SPECS, WIND_DOWN_PROMPT

logger = logging.getLogger(__name__)


_TRUNCATION_RECOVERY_TURNS = 2
_INCOMPLETE_EVIDENCE_RESPONSE = (
    "The analysis could not be completed because the available evidence result was truncated."
)
_MISSING_FINAL_EVIDENCE_RESPONSE = (
    "The analysis could not be completed because no complete final evidence query was selected."
)
_INCOMPLETE_ANALYTICAL_RECOVERY_RESPONSE = (
    "The analysis could not be completed because the required analytical recovery did not complete."
)


def _explicit_row_list_request(messages: list[dict]) -> bool:
    question = next(
        (message.get("content") for message in reversed(messages) if message.get("role") == "user"),
        None,
    )
    if not isinstance(question, str):
        return False
    if re.search(
        r"\blist(?:\s+out)?\s+(?:the\s+)?(?:total\s+)?(?:no\.?|number|count|percentage)\s+of\b",
        question,
        re.I,
    ):
        return False
    if re.search(
        r"(?:列出|列举)[^。？?!]{0,30}(?:总数|数量|个数|多少|百分比|比例)",
        question,
    ):
        return False
    return bool(re.search(
        r"\blist(?:\s+out)?\s+(?:the|all|each|every|top|bottom)\b|列出|列举",
        question,
        re.I,
    ))


def _explicit_ranked_request(messages: list[dict]) -> bool:
    question = next(
        (message.get("content") for message in reversed(messages) if message.get("role") == "user"),
        None,
    )
    return isinstance(question, str) and bool(
        re.search(r"\b(?:top|highest|lowest)\b|最高|最低|前[一二三四五六七八九十\d]+", question, re.I)
    )


def _scalar_aggregate_query(sql: str | None) -> bool:
    if not sql:
        return False
    try:
        statement = sqlglot.parse_one(sql, read="postgres")
    except sqlglot_errors.SqlglotError:
        return False
    if not isinstance(statement, sqlglot.exp.Select) or statement.args.get("group"):
        return False
    if len(statement.expressions) != 1:
        return False
    projection = statement.expressions[0]
    if isinstance(projection, sqlglot.exp.Alias):
        projection = projection.this
    return isinstance(projection, sqlglot.exp.AggFunc)


_GROUNDING_TOOLS = frozenset(
    {
        "find_ontology_entities",
        "get_ontology_entity",
        "get_modeled_sql_recipe",
        "find_entity_paths",
        "find_properties",
        "list_ontology_entities",
    }
)


def _query_route_fingerprint(arguments: dict) -> str | None:
    """Return a private, formatting-insensitive fingerprint for one query route.

    This is deliberately an execution-local control value: it is never added to
    tool results or traces.  When a statement cannot be parsed, the controller
    leaves it unguarded rather than risking a false equivalence match.
    """
    source = arguments.get("sql")
    if not isinstance(source, str) or not source.strip():
        return None
    try:
        normalized = sqlglot.parse_one(source, read="postgres").sql(dialect="postgres", pretty=False)
    except sqlglot_errors.SqlglotError:
        return None
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _query_preflight_fingerprint(arguments: dict) -> str | None:
    """Identify one preflightable Modeled SQL statement for this Agent run."""
    sql = arguments.get("sql")
    if not isinstance(sql, str) or not sql.strip():
        return None
    try:
        payload = json.dumps(
            {
                "sql": sql,
                "parameters": arguments.get("parameters", {}),
                "expected_schema_ver": arguments.get("expected_schema_ver"),
            },
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        )
    except (TypeError, ValueError):
        return None
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def requires_truncation_recovery(sql: object, data: object) -> bool:
    """Return whether an execute result was cut by a service response budget.

    A backend may mark an explicitly bounded query as truncated after probing
    for one more row.  That marker does not invalidate the query's intentional
    top-N result when its authored limit fits within the effective row limit.
    """
    if not isinstance(data, dict) or data.get("truncated") is not True:
        return False
    metadata = data.get("metadata")
    reasons = metadata.get("truncation_reasons") if isinstance(metadata, dict) else None
    if not isinstance(reasons, list) or set(reasons) != {"row_limit"}:
        return True
    effective_limit = metadata.get("effective_limit")
    explicit_limit = _TruncationController._explicit_limit(sql)
    return not (
        isinstance(effective_limit, int)
        and not isinstance(effective_limit, bool)
        and explicit_limit is not None
        and explicit_limit <= effective_limit
    )


class _QueryPreflightController:
    """Require static validation before the Reference Agent reads the A-Box."""

    def __init__(self) -> None:
        self._validated_queries: dict[str, str] = {}
        self._validated_arguments: dict[str, dict] = {}
        self._rejected_arguments: dict[str, dict] = {}

    def route(self, name: str, arguments: dict) -> dict:
        if name != "query_abox" or arguments.get("mode", "execute") != "execute":
            return arguments
        if arguments.get("preflight_id"):
            rejected = self._rejected_arguments.get(arguments["preflight_id"])
            if rejected is not None:
                return {**rejected, "mode": "validate"}
            return {"preflight_id": arguments["preflight_id"]}
        fingerprint = _query_preflight_fingerprint(arguments)
        if fingerprint is not None and fingerprint in self._validated_queries:
            return {"preflight_id": self._validated_queries[fingerprint]}
        return {**arguments, "mode": "validate"}

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        if name == "query_abox" and arguments.get("mode", "execute") == "execute":
            fingerprint = _query_preflight_fingerprint(arguments)
            rejected = (outcome.get("error") or {}).get("code") == "preflight_authorization_rejected"
            if outcome.get("ok") or rejected:
                if fingerprint is not None:
                    used_id = self._validated_queries.pop(fingerprint, None)
                    if used_id is not None:
                        if rejected:
                            self._rejected_arguments[used_id] = self._validated_arguments[used_id]
                        self._validated_arguments.pop(used_id, None)
                preflight_id = arguments.get("preflight_id")
                if preflight_id is not None:
                    if rejected and preflight_id in self._validated_arguments:
                        self._rejected_arguments[preflight_id] = self._validated_arguments[preflight_id]
                    self._validated_queries = {
                        key: value for key, value in self._validated_queries.items()
                        if value != preflight_id
                    }
                    self._validated_arguments.pop(preflight_id, None)
            return
        if name != "query_abox" or arguments.get("mode") != "validate" or not outcome.get("ok"):
            return
        fingerprint = _query_preflight_fingerprint(arguments)
        preflight_id = (outcome.get("data") or {}).get("preflight_id")
        if fingerprint is not None and isinstance(preflight_id, str):
            self._validated_queries[fingerprint] = preflight_id
            self._validated_arguments[preflight_id] = arguments

    def semantic_arguments(self, routed: dict, authored: dict) -> dict:
        preflight_id = routed.get("preflight_id")
        validated = self._validated_arguments.get(preflight_id) if isinstance(preflight_id, str) else None
        return {**validated, "mode": "execute"} if validated is not None else authored


class _FinalPreflightExecutionController:
    """Reserve one final-turn opportunity to execute exact validated evidence."""

    def __init__(self) -> None:
        self._pending_fingerprint: str | None = None
        self._pending_preflight_id: str | None = None
        self._execution_claimed = False

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        if (
            name != "query_abox"
            or arguments.get("mode") != "validate"
            or not outcome.get("ok")
        ):
            return
        self._pending_fingerprint = _query_preflight_fingerprint(arguments)
        self._pending_preflight_id = (outcome.get("data") or {}).get("preflight_id")

    @property
    def pending(self) -> bool:
        return self._pending_fingerprint is not None

    def clear(self) -> None:
        self._pending_fingerprint = None
        self._pending_preflight_id = None
        self._execution_claimed = False

    def directive(self) -> str:
        return (
            "Execute the exact preflighted Modeled SQL now with query_abox using only "
            f"preflight_id={self._pending_preflight_id}. "
            "Do not explore, plan, validate again, or alter the request."
        )

    def guard(self, name: str, arguments: dict) -> dict | None:
        if not self.pending:
            return None
        if (
            name == "query_abox"
            and arguments.get("mode", "execute") == "execute"
            and (
                _query_preflight_fingerprint(arguments) == self._pending_fingerprint
                or arguments.get("preflight_id") == self._pending_preflight_id
            )
            and not self._execution_claimed
        ):
            self._execution_claimed = True
            return None
        return {
            "ok": False,
            "error": {
                "code": "repair_guard",
                "message": "only the exact preflighted query may execute during the final evidence turn",
                "details": {"repair_class": "strategy_reset_required"},
                "repair": {
                    "circuit": "open",
                    "next_step": "Execute the validated preflight_id without SQL or parameters.",
                },
            },
        }

    def finish_extension_batch(self, outcomes: list[tuple[str, str, dict, dict]]) -> str | None:
        if not self._execution_claimed:
            return None
        for _, name, arguments, outcome in outcomes:
            if name != "query_abox" or not (
                _query_preflight_fingerprint(arguments) == self._pending_fingerprint
                or arguments.get("preflight_id") == self._pending_preflight_id
            ):
                continue
            if outcome.get("ok"):
                self.clear()
                return "executed"
            if (outcome.get("error") or {}).get("code") == "preflight_authorization_rejected":
                self.clear()
                return "authorization_rejected"
            self._execution_claimed = False
            return "backend_failed"
        self._execution_claimed = False
        return "backend_failed"


class _TruncationController:
    """Require complete bounded analytical evidence after a truncated read."""

    def __init__(self) -> None:
        self.pending = False

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        if name != "query_abox" or arguments.get("mode", "execute") != "execute" or not outcome.get("ok"):
            return
        data = outcome.get("data") or {}
        if self._needs_recovery(arguments.get("sql"), data):
            self.pending = True
        elif self.pending and self._is_bounded_analysis(arguments.get("sql")):
            self.pending = False

    @staticmethod
    def _needs_recovery(sql: object, data: object) -> bool:
        return requires_truncation_recovery(sql, data)

    @staticmethod
    def _explicit_limit(sql: object) -> int | None:
        if not isinstance(sql, str):
            return None
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return None
        limit = statement.args.get("limit")
        expression = limit.expression if isinstance(limit, sqlglot.exp.Limit) else None
        if not isinstance(expression, sqlglot.exp.Literal) or not expression.is_int:
            return None
        return int(expression.this)

    @staticmethod
    def _is_bounded_analysis(sql: object) -> bool:
        if not isinstance(sql, str):
            return False
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return False
        if not isinstance(statement, sqlglot.exp.Select):
            return False
        has_scalar_aggregate = any(
            aggregate.find_ancestor(sqlglot.exp.Select) is statement
            and aggregate.find_ancestor(sqlglot.exp.Window) is None
            for aggregate in statement.find_all(sqlglot.exp.AggFunc)
        )
        # A non-grouped aggregate has exactly one result row.  Requiring a
        # syntactic LIMIT here rejects ordinary count/percentage recoveries
        # despite their result being intrinsically bounded.
        if has_scalar_aggregate and statement.args.get("group") is None:
            return True
        return statement.args.get("limit") is not None and (
            has_scalar_aggregate or statement.find(sqlglot.exp.Order) is not None
        )


@dataclass(frozen=True)
class _AnalyticalRoute:
    """One declared public route suitable for a bounded evidence query."""

    root_model: str
    models: frozenset[str]
    hops: tuple[tuple[str, str, str], ...]


def _semantic_link_graph(
    route: _AnalyticalRoute, catalog: SemanticCatalog
) -> tuple[tuple[str, str, str], ...] | None:
    """Identify declared Links independently of their public traversal direction."""
    relationships: list[tuple[str, str, str]] = []
    for source, link, target in route.hops:
        try:
            navigation = catalog.navigation(source, link)
        except OdaError:
            return None
        if navigation.target_model != target:
            return None
        if navigation.is_inverse:
            if navigation.inverse_name is None:
                return None
            relationships.append(
                (navigation.target_model, navigation.inverse_name, navigation.source_model)
            )
        else:
            relationships.append(
                (navigation.source_model, navigation.name, navigation.target_model)
            )
    return tuple(sorted(relationships))


@dataclass(frozen=True)
class _EvidencePlan:
    """The final-output contract declared before authoring analytical SQL."""

    route: _AnalyticalRoute
    projection_aliases: tuple[str, ...]
    filters: tuple[tuple[str, str, str], ...]
    result_shape: str
    intermediate_projection_aliases: frozenset[tuple[str, ...]] = frozenset()


class _AnalyticalPlanController:
    """Bind cross-Model analytical evidence to one discovered public route."""

    _ANALYTICAL_RECIPES = frozenset(
        {"grouped_aggregate", "ranked_aggregate", "multi_model_aggregate", "segmented_aggregate"}
    )

    def __init__(
        self, catalog: SemanticCatalog | None = None, *, row_list_requested: bool = False
    ) -> None:
        self._catalog = catalog
        self._row_list_requested = row_list_requested
        self._discovered_routes: set[_AnalyticalRoute] = set()
        self._evidence_plans: set[_EvidencePlan] = set()
        self._row_lookup_routes: set[_AnalyticalRoute] = set()

    def guard(self, name: str, arguments: dict) -> dict | None:
        if name != "query_abox" or arguments.get("mode", "execute") not in {"validate", "execute"}:
            return None
        route = self._analytical_query_route(arguments.get("sql"))
        if route is None or any(
            self._matches_planned_route(route, plan.route)
            and self._matches_output(arguments.get("sql"), plan)
            for plan in self._evidence_plans
        ):
            return None
        if self._row_list_requested:
            row_route = self._row_lookup_route(arguments.get("sql"))
            if row_route is not None and any(
                self._matches_planned_route(row_route, discovered)
                for discovered in self._row_lookup_routes
            ):
                return None
        details = {"repair_class": "analytical_plan_required"}
        return {
            "ok": False,
            "error": error_payload(
                "validation_error",
                "cross-Model analytical evidence requires its discovered public Link path and recipe",
                details=details,
            ),
        }

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        if not outcome.get("ok"):
            return
        if name == "find_entity_paths":
            self._discovered_routes.update(self._routes_from_paths(outcome.get("data")))
            return
        if name != "get_modeled_sql_recipe":
            return
        route = self._recipe_route(arguments, outcome.get("data"))
        if route is None or route not in self._discovered_routes:
            return
        if arguments.get("recipe") == "row_lookup":
            self._row_lookup_routes.add(route)
            return
        if arguments.get("recipe") not in self._ANALYTICAL_RECIPES:
            return
        plan = self._evidence_plan(arguments.get("evidence_plan"), route, outcome.get("data"))
        if plan is not None:
            self._evidence_plans.add(plan)

    def _row_lookup_route(self, sql: object) -> _AnalyticalRoute | None:
        if not isinstance(sql, str):
            return None
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return None
        if not isinstance(statement, sqlglot.exp.Select):
            return None
        if statement.args.get("limit") is None:
            return None
        if any(isinstance(node, (sqlglot.exp.AggFunc, sqlglot.exp.Div, sqlglot.exp.Window))
               for node in statement.walk()):
            return None
        if statement.find(sqlglot.exp.Group) or statement.find(sqlglot.exp.Having):
            return None
        if any(
            extract.find_ancestor(sqlglot.exp.Where) is None
            for extract in statement.find_all(sqlglot.exp.Extract)
        ):
            return None
        return self._query_route(sql, require_analytical=False)

    @staticmethod
    def _routes_from_paths(data: object) -> set[_AnalyticalRoute]:
        if not isinstance(data, dict) or not isinstance(data.get("paths"), list):
            return set()
        return {
            route
            for path in data["paths"]
            if isinstance(path, dict)
            for route in [_AnalyticalPlanController._route_from_hops(path.get("hops"))]
            if route is not None
        }

    @staticmethod
    def _recipe_route(arguments: dict, data: object) -> _AnalyticalRoute | None:
        if not isinstance(data, dict):
            return None
        path_context = data.get("path_context")
        route = (
            _AnalyticalPlanController._route_from_hops(path_context.get("hops"))
            if isinstance(path_context, dict)
            else None
        )
        root_model = arguments.get("root_model")
        link_path = arguments.get("link_path")
        if (
            route is None
            or not isinstance(root_model, str)
            or route.root_model != root_model
            or not isinstance(link_path, list)
            or tuple(link_path) != tuple(hop[1] for hop in route.hops)
        ):
            return None
        return route

    @staticmethod
    def _route_from_hops(hops: object) -> _AnalyticalRoute | None:
        if not isinstance(hops, list) or not hops or not isinstance(hops[0], dict):
            return None
        root_model = hops[0].get("from")
        if not isinstance(root_model, str):
            return None
        models = {root_model}
        route_hops: list[tuple[str, str, str]] = []
        for hop in hops:
            if not isinstance(hop, dict):
                return None
            source = hop.get("from")
            target = hop.get("to")
            link = hop.get("link")
            if not isinstance(source, str) or not isinstance(target, str) or not isinstance(link, str):
                return None
            models.add(source)
            models.add(target)
            route_hops.append((source, link, target))
        return _AnalyticalRoute(root_model, frozenset(models), tuple(route_hops))

    @staticmethod
    def _matches(query: _AnalyticalRoute, plan: _AnalyticalRoute) -> bool:
        return (
            query.models == plan.models
            and query.hops == plan.hops
        )

    def _matches_planned_route(
        self, query: _AnalyticalRoute, plan: _AnalyticalRoute
    ) -> bool:
        if query.root_model != plan.root_model or query.models != plan.models:
            return False
        if self._catalog is None:
            return self._matches(query, plan)
        query_graph = _semantic_link_graph(query, self._catalog)
        plan_graph = _semantic_link_graph(plan, self._catalog)
        return query_graph is not None and query_graph == plan_graph

    @staticmethod
    def _evidence_plan(
        raw: object, route: _AnalyticalRoute | None, recipe_data: object
    ) -> _EvidencePlan | None:
        if route is None or not isinstance(raw, dict):
            return None
        root_grain = raw.get("root_grain")
        aliases = raw.get("final_projection_aliases")
        filters = raw.get("filters")
        result_shape = raw.get("result_shape")
        if (
            root_grain != route.root_model
            or not isinstance(aliases, list)
            or not aliases
            or not all(isinstance(alias, str) and alias for alias in aliases)
            or len(set(aliases)) != len(aliases)
            or not isinstance(filters, list)
            or result_shape not in {"scalar", "bounded_rows"}
        ):
            return None
        normalized_filters: list[tuple[str, str, str]] = []
        for item in filters:
            if not isinstance(item, dict):
                return None
            property_name, operator, parameter = (
                item.get("property"), item.get("operator"), item.get("parameter")
            )
            if not all(isinstance(value, str) for value in (property_name, operator, parameter)):
                return None
            normalized_filters.append((property_name, operator, parameter))
        intermediate_aliases: set[tuple[str, ...]] = set()
        if isinstance(recipe_data, dict) and isinstance(recipe_data.get("stages"), list):
            for stage in recipe_data["stages"]:
                columns = stage.get("output_columns") if isinstance(stage, dict) else None
                if isinstance(columns, list) and columns and all(
                    isinstance(column, str) and column for column in columns
                ):
                    intermediate_aliases.add(tuple(columns))
        return _EvidencePlan(
            route,
            tuple(aliases),
            tuple(normalized_filters),
            result_shape,
            frozenset(intermediate_aliases),
        )

    @staticmethod
    def _matches_output(sql: object, plan: _EvidencePlan) -> bool:
        if not isinstance(sql, str):
            return False
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return False
        aliases = tuple(expression.alias_or_name for expression in statement.expressions)
        if aliases in plan.intermediate_projection_aliases:
            return statement.args.get("limit") is not None
        if aliases != plan.projection_aliases:
            return False
        if not set(plan.filters) <= _AnalyticalPlanController._filter_terms(statement):
            return False
        if plan.result_shape == "scalar":
            return (
                statement.find(sqlglot.exp.Group) is None
                and any(
                    isinstance(node, sqlglot.exp.AggFunc)
                    for expression in statement.expressions
                    for node in expression.walk()
                )
            )
        return statement.args.get("limit") is not None

    @staticmethod
    def _filter_terms(statement: sqlglot.exp.Expression) -> set[tuple[str, str, str]]:
        operators = {sqlglot.exp.EQ: "=", sqlglot.exp.NEQ: "!=", sqlglot.exp.LT: "<",
                     sqlglot.exp.LTE: "<=", sqlglot.exp.GT: ">", sqlglot.exp.GTE: ">="}
        inverse = {"=": "=", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
        terms: set[tuple[str, str, str]] = set()
        predicates = (*statement.find_all(sqlglot.exp.Where), *statement.find_all(sqlglot.exp.Having))
        for predicate in predicates:
            for expression in predicate.walk():
                operator = operators.get(type(expression))
                if operator is None:
                    continue
                for column, value, comparison in ((expression.left, expression.right, operator),
                                                   (expression.right, expression.left, inverse[operator])):
                    if isinstance(column, sqlglot.exp.Column):
                        rendered = value.sql(dialect="postgres")
                        if isinstance(value, sqlglot.exp.Placeholder) and value.name:
                            terms.add((column.name, comparison, value.name))
                            continue
                        if rendered.startswith(":") and len(rendered) > 1:
                            terms.add((column.name, comparison, rendered[1:]))
        return terms

    def _analytical_query_route(self, sql: object) -> _AnalyticalRoute | None:
        return self._query_route(sql, require_analytical=True)

    def _query_route(
        self, sql: object, *, require_analytical: bool
    ) -> _AnalyticalRoute | None:
        if not isinstance(sql, str) or not sql.strip():
            return None
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return None

        cte_names = {
            cte.alias_or_name
            for cte in statement.find_all(sqlglot.exp.CTE)
            if cte.alias_or_name
        }
        tables = [
            table
            for table in statement.find_all(sqlglot.exp.Table)
            if table.name not in cte_names
        ]
        models = frozenset(table.name for table in tables)
        if len(models) < 2 or (
            require_analytical and not self._is_analytical(statement, self._catalog)
        ):
            return None
        hops = self._canonical_hops(statement, tables)
        return _AnalyticalRoute(tables[0].name, models, hops)

    def _canonical_hops(
        self, statement: sqlglot.exp.Expression, tables: list[sqlglot.exp.Table]
    ) -> tuple[tuple[str, str, str], ...]:
        aliases = {
            table.alias_or_name: table.name
            for table in tables
            if table.alias_or_name
        }
        hops: list[tuple[str, str, str]] = []
        for join in statement.find_all(sqlglot.exp.Join):
            predicate = join.args.get("on")
            if predicate is None:
                continue
            for equality in predicate.find_all(sqlglot.exp.EQ):
                hop = self._link_hop(equality, aliases)
                if hop is not None:
                    hops.append(hop)
                    break

        model_names = {table.name for table in tables}
        for scope in traverse_scope(statement):
            if not isinstance(scope.expression.parent, sqlglot.exp.Exists):
                continue
            where = scope.expression.args.get("where")
            if not isinstance(where, sqlglot.exp.Where):
                continue
            local_aliases = _AnalyticalPlanController._scope_model_aliases(scope, model_names)
            visible_aliases = _AnalyticalPlanController._visible_model_aliases(scope, model_names)
            for equality in where.find_all(sqlglot.exp.EQ):
                if equality.find_ancestor(sqlglot.exp.Select) is not scope.expression:
                    continue
                operands = self._link_operands(equality)
                if operands is None:
                    continue
                source, relation = operands
                if (source.table in local_aliases) == (relation.name in local_aliases):
                    continue
                hop = self._link_hop(equality, visible_aliases)
                if hop is not None:
                    hops.append(hop)
        return tuple(dict.fromkeys(hops))

    @staticmethod
    def _link_operands(
        equality: sqlglot.exp.EQ,
    ) -> tuple[sqlglot.exp.Column, sqlglot.exp.Column] | None:
        left, right = equality.left, equality.right
        if not isinstance(left, sqlglot.exp.Column) or not isinstance(right, sqlglot.exp.Column):
            return None
        source, relation = (left, right) if left.table else (right, left)
        return source, relation

    def _link_hop(
        self, equality: sqlglot.exp.EQ, aliases: dict[str, str]
    ) -> tuple[str, str, str] | None:
        operands = _AnalyticalPlanController._link_operands(equality)
        if operands is None:
            return None
        source, relation = operands
        if source.table not in aliases or relation.table or relation.name not in aliases:
            return None
        source_model, target_model = aliases[source.table], aliases[relation.name]
        if self._catalog is None:
            return None
        try:
            navigation = self._catalog.navigation(source_model, source.name)
        except OdaError:
            return None
        if navigation.target_model != target_model:
            return None
        return source_model, navigation.name, target_model

    @staticmethod
    def _scope_model_aliases(scope: Scope, model_names: set[str]) -> dict[str, str]:
        return {
            alias: source.name
            for alias, source in scope.sources.items()
            if isinstance(source, sqlglot.exp.Table)
            and source.name in model_names
        }

    @staticmethod
    def _visible_model_aliases(scope: Scope, model_names: set[str]) -> dict[str, str]:
        aliases: dict[str, str] = {}
        current: Scope | None = scope
        while current is not None:
            for alias, model in _AnalyticalPlanController._scope_model_aliases(
                current, model_names
            ).items():
                aliases.setdefault(alias, model)
            current = current.parent
        return aliases

    @staticmethod
    def _is_identity_order(
        statement: sqlglot.exp.Expression, catalog: SemanticCatalog | None
    ) -> bool:
        if catalog is None:
            return False
        tables = list(statement.find_all(sqlglot.exp.Table))
        order = statement.args.get("order")
        if not tables or not isinstance(order, sqlglot.exp.Order):
            return False
        root = tables[0]
        try:
            model = catalog.model(root.name)
        except OdaError:
            return False
        key_sources = {
            column.source for column in model.hidden if column.name in model.key_columns
        }
        public_keys = {
            column.name for column in model.columns if column.source in key_sources
        }
        projected_key_aliases = {
            projection.alias: projection.this.name
            for projection in statement.expressions
            if isinstance(projection, sqlglot.exp.Alias)
            and isinstance(projection.this, sqlglot.exp.Column)
            and projection.this.table == root.alias_or_name
            and projection.this.name in public_keys
        }
        ordered_keys: set[str] = set()
        for expression in order.expressions:
            column = expression.this
            if not isinstance(column, sqlglot.exp.Column):
                return False
            if column.table == root.alias_or_name and column.name in public_keys:
                ordered_keys.add(column.name)
            elif not column.table and column.name in projected_key_aliases:
                ordered_keys.add(projected_key_aliases[column.name])
            else:
                return False
        return (
            bool(public_keys)
            and len(order.expressions) == len(ordered_keys)
            and ordered_keys == public_keys
        )

    @staticmethod
    def _is_analytical(
        statement: sqlglot.exp.Expression, catalog: SemanticCatalog | None = None
    ) -> bool:
        if any(isinstance(expression, sqlglot.exp.AggFunc) for expression in statement.walk()):
            return True
        if any(isinstance(expression, sqlglot.exp.Div) for expression in statement.walk()):
            return True
        if any(
            extract.find_ancestor(sqlglot.exp.Where) is None
            for extract in statement.find_all(sqlglot.exp.Extract)
        ):
            return True
        if statement.find(sqlglot.exp.Order) is not None and statement.find(sqlglot.exp.Limit) is not None:
            return not _AnalyticalPlanController._is_identity_order(statement, catalog)
        return False

    @staticmethod
    def _analytical_shape(sql: object) -> str:
        """Return the public planning shape inferred from one rejected statement."""
        if not isinstance(sql, str):
            return "aggregate"
        try:
            statement = sqlglot.parse_one(sql, read="postgres")
        except sqlglot_errors.SqlglotError:
            return "aggregate"
        if any(isinstance(expression, sqlglot.exp.Div) for expression in statement.walk()):
            return "ratio"
        if statement.find(sqlglot.exp.Order) is not None and statement.find(sqlglot.exp.Limit) is not None:
            return "ranking"
        if statement.find(sqlglot.exp.Extract) is not None:
            return "time_comparison"
        if statement.find(sqlglot.exp.Group) is not None:
            return "segmentation"
        return "aggregate"


def is_cross_model_analytical_query(
    sql: object, catalog: SemanticCatalog | None = None
) -> bool:
    """Whether Modeled SQL needs a public analytical route and recipe."""
    if not isinstance(sql, str) or not sql.strip():
        return False
    try:
        statement = sqlglot.parse_one(sql, read="postgres")
    except sqlglot_errors.SqlglotError:
        return False
    cte_names = {
        cte.alias_or_name
        for cte in statement.find_all(sqlglot.exp.CTE)
        if cte.alias_or_name
    }
    models = {
        table.name
        for table in statement.find_all(sqlglot.exp.Table)
        if table.name not in cte_names
    }
    return len(models) >= 2 and _AnalyticalPlanController._is_analytical(statement, catalog)


@dataclass
class _AnalyticalRecovery:
    """Grounding evidence required before retrying one failed analytical route."""

    route: _AnalyticalRoute
    path_found: bool = False
    recipe_found: bool = False


@dataclass
class _AnalyticalPlanRecovery:
    """Grounding required after an analytical query was rejected before planning."""

    route: _AnalyticalRoute
    models: tuple[str, ...]
    shape: str
    scalar_aggregate_rejected: bool = False
    path_found: bool = False
    recipe_found: bool = False
    row_lookup_found: bool = False
    directive_delivered: bool = False
    recovered_routes: set[_AnalyticalRoute] = field(default_factory=set)


class _RepairController:
    """Keep repair guidance and retry limits local to one agent turn."""

    def __init__(
        self, catalog: SemanticCatalog | None = None, *, row_list_requested: bool = False
    ) -> None:
        self._catalog = catalog
        self._row_list_requested = row_list_requested
        self._streaks: dict[tuple[str, str, str], int] = {}
        self._open_classes_by_route: dict[str, set[str]] = {}
        self._analytical_recoveries: list[_AnalyticalRecovery] = []
        self._analytical_plan_recovery: _AnalyticalPlanRecovery | None = None

    def guard(self, name: str, arguments: dict) -> dict | None:
        if name != "query_abox":
            return None
        recovery_task = self.analytical_plan_recovery_task()
        if (
            recovery_task is not None
            and is_cross_model_analytical_query(arguments.get("sql"), self._catalog)
            and not self._matching_row_lookup_recovery_route(arguments.get("sql"))
        ):
            return {
                "ok": False,
                "error": {
                    "code": "repair_guard",
                    "message": "analytical planning requires a public Link path and aggregate recipe",
                    "details": {"repair_class": "strategy_reset_required"},
                    "repair": {
                        "circuit": "open",
                        "next_step": "Call find_entity_paths and get_modeled_sql_recipe before another analytical query.",
                        "analytical_recovery": recovery_task,
                    },
                },
            }
        recovery = self._recovery_for(arguments)
        if recovery is not None and not (recovery.path_found and recovery.recipe_found):
            return {
                "ok": False,
                "error": {
                    "code": "repair_guard",
                    "message": "analytical recovery requires a public Link path and aggregate recipe",
                    "details": {"repair_class": "strategy_reset_required"},
                    "repair": {"circuit": "open", "next_step": "Call find_entity_paths and get_modeled_sql_recipe before retrying analytical evidence."},
                },
            }
        fingerprint = _query_route_fingerprint(arguments)
        if fingerprint is None:
            return None
        blocked = sorted(self._open_classes_by_route.get(fingerprint, ()))
        if not blocked:
            return None
        return {
            "ok": False,
            "error": {
                "code": "repair_guard",
                "message": "a repeated query strategy is blocked until the ontology is re-checked",
                "hint": (
                    "Use get_ontology_entity, find_entity_paths, find_properties, or ontology discovery before "
                    "another query_abox call; alternatively answer only from successful evidence already gathered."
                ),
                "details": {
                    "repair_class": "strategy_reset_required",
                    "blocked_repair_classes": blocked,
                },
                "repair": {
                    "circuit": "open",
                    "blocked_repair_classes": blocked,
                    "next_step": "Re-check the ontology or answer from gathered evidence; do not retry the same query route.",
                },
            },
        }

    def observe(self, name: str, arguments: dict, outcome: dict) -> None:
        """Attach bounded repair guidance and open/clear the query circuit."""
        if outcome.get("ok"):
            self._record_analytical_plan_recovery(name, arguments, outcome.get("data"))
            if name == "find_entity_paths":
                self._record_recovery_paths(outcome.get("data"))
            elif name == "get_modeled_sql_recipe":
                self._record_recovery_recipe(arguments, outcome.get("data"))
            if name in _GROUNDING_TOOLS:
                self._open_classes_by_route.clear()
            if name == "query_abox" and arguments.get("mode", "execute") == "execute":
                self._clear_row_lookup_plan_recovery(arguments)
                self._clear_recovery(arguments)
                fingerprint = _query_route_fingerprint(arguments)
                if fingerprint is not None:
                    self._open_classes_by_route.pop(fingerprint, None)
                    self._streaks = {
                        key: count for key, count in self._streaks.items() if key[2] != fingerprint
                    }
            return

        error = outcome.get("error")
        if not isinstance(error, dict) or error.get("code") == "repair_guard":
            return
        details = error.get("details")
        repair_class = details.get("repair_class") if isinstance(details, dict) else None
        if not isinstance(repair_class, str) or repair_class not in _REPAIR_DIRECTIVES:
            return
        if name == "query_abox" and repair_class == "analytical_plan_required":
            self.open_analytical_plan_recovery(arguments)
        if name == "query_abox" and repair_class in ANALYTICAL_QUERY_RECOVERY_CLASSES:
            self._open_recovery(arguments)

        fingerprint = _query_route_fingerprint(arguments) if name == "query_abox" else ""
        if name == "query_abox" and fingerprint is None:
            attempt = 1
            opens_circuit = False
        else:
            key = (name, repair_class, fingerprint)
            attempt = self._streaks.get(key, 0) + 1
            self._streaks[key] = attempt
            opens_circuit = repair_class == "schema_mapping_required" or attempt >= 2
            if opens_circuit and name == "query_abox":
                self._open_classes_by_route.setdefault(fingerprint, set()).add(repair_class)
        error["repair"] = {
            **repair_requirements(details),
            "attempt": attempt,
            "circuit": "open" if opens_circuit and name == "query_abox" else "closed",
        }
        if repair_class == "analytical_plan_required":
            task = self.analytical_plan_recovery_task()
            if task is not None:
                error["repair"]["analytical_recovery"] = task

    def _recovery_for(self, arguments: dict) -> _AnalyticalRecovery | None:
        route = self._analytical_query_route(arguments.get("sql"))
        if route is None:
            return None
        return next(
            (
                recovery
                for recovery in self._analytical_recoveries
                if _AnalyticalPlanController._matches(route, recovery.route)
            ),
            None,
        )

    def _open_recovery(self, arguments: dict) -> None:
        route = self._analytical_query_route(arguments.get("sql"))
        if route is None or self._recovery_for(arguments) is not None:
            return
        self._analytical_recoveries.append(_AnalyticalRecovery(route))

    def open_analytical_plan_recovery(self, arguments: dict) -> None:
        """Record the public planning task for an unplanned analytical query."""
        if self._analytical_plan_recovery is not None:
            return
        route = self._analytical_query_route(arguments.get("sql"))
        if route is None:
            return
        self._analytical_plan_recovery = _AnalyticalPlanRecovery(
            route=route,
            models=tuple(sorted(route.models)),
            shape=_AnalyticalPlanController._analytical_shape(arguments.get("sql")),
            scalar_aggregate_rejected=_scalar_aggregate_query(arguments.get("sql")),
        )

    def _analytical_query_route(self, sql: object) -> _AnalyticalRoute | None:
        return _AnalyticalPlanController(self._catalog)._analytical_query_route(sql)

    def analytical_plan_recovery_task(self) -> dict | None:
        """Return the public task the Agent must complete before analytical evidence."""
        recovery = self._analytical_plan_recovery
        if recovery is None or (recovery.path_found and recovery.recipe_found):
            return None
        return {
            "models": list(recovery.models),
            "shape": recovery.shape,
            "required_tools": ["find_entity_paths", "get_modeled_sql_recipe"],
        }

    def next_analytical_plan_recovery_directive(self) -> str | None:
        """Render concise Agent guidance without exposing mappings or private SQL state."""
        task = self.analytical_plan_recovery_task()
        recovery = self._analytical_plan_recovery
        if task is None or recovery is None or recovery.directive_delivered:
            return None
        recovery.directive_delivered = True
        models = ", ".join(task["models"])
        if self._row_list_requested and recovery.scalar_aggregate_rejected:
            return (
                "Row-list recovery is required before an evidence-based answer. "
                f"The public Models are {models}. COUNT(*) is exploratory and cannot answer "
                "the request to list records. Call find_entity_paths, then get_modeled_sql_recipe "
                "with recipe=row_lookup on the discovered public Link path. "
                "Project the requested record fields with aliases, preserve the question's filters, "
                "and execute a bounded row-list query with query_abox. "
                "Do not switch to an aggregate recipe for this record-list request."
            )
        return (
            "Analytical recovery is required before an evidence-based answer. "
            f"The public Models are {models}; the requested analytical shape is {task['shape']}. "
            "Call find_entity_paths, then get_modeled_sql_recipe before query_abox. "
            "Choose the business root, exact public Link path, compatible recipe, filters, and final projection plan "
            "from the returned public ontology data. Do not call query_abox or answer from this rejected analysis yet."
        )

    def _record_analytical_plan_recovery(
        self, name: str, arguments: dict, data: object
    ) -> None:
        recovery = self._analytical_plan_recovery
        if recovery is None:
            return
        if name == "find_entity_paths":
            paths = _AnalyticalPlanController._routes_from_paths(data)
            recovery.recovered_routes.update(
                path for path in paths if self._matches_recovery_route(recovery.route, path)
            )
            recovery.path_found = bool(recovery.recovered_routes)
        elif name == "get_modeled_sql_recipe" and recovery.path_found:
            route = _AnalyticalPlanController._recipe_route(arguments, data)
            if arguments.get("recipe") == "row_lookup":
                recovery.row_lookup_found = (
                    route is not None
                    and route in recovery.recovered_routes
                    and self._matches_recovery_route(recovery.route, route)
                )
                return
            recovery.row_lookup_found = False
            if arguments.get("recipe") not in _AnalyticalPlanController._ANALYTICAL_RECIPES:
                return
            plan = _AnalyticalPlanController._evidence_plan(
                arguments.get("evidence_plan"), route, data
            )
            recovery.recipe_found = (
                route is not None
                and plan is not None
                and route in recovery.recovered_routes
            )
        if recovery.path_found and recovery.recipe_found:
            self._analytical_plan_recovery = None

    def _clear_row_lookup_plan_recovery(self, arguments: dict) -> None:
        if self._matching_row_lookup_recovery_route(arguments.get("sql")):
            self._analytical_plan_recovery = None

    def _matching_row_lookup_recovery_route(self, sql: object) -> bool:
        recovery = self._analytical_plan_recovery
        if (
            not self._row_list_requested
            or recovery is None
            or not recovery.scalar_aggregate_rejected
            or not recovery.row_lookup_found
        ):
            return False
        route = _AnalyticalPlanController(self._catalog)._row_lookup_route(sql)
        return route is not None and self._matches_recovery_route(recovery.route, route)

    def _matches_recovery_route(
        self, rejected: _AnalyticalRoute, recovered: _AnalyticalRoute
    ) -> bool:
        """Match recovery evidence by declared Link identity, not traversal orientation.

        This guard exists only for completing an ``analytical_plan_required``
        recovery. Final Modeled SQL remains bound to its exact discovered route
        and evidence plan by ``_AnalyticalPlanController``.
        """
        if rejected.models != recovered.models:
            return False
        if self._catalog is None:
            return _AnalyticalPlanController._matches(rejected, recovered)
        rejected_graph = _semantic_link_graph(rejected, self._catalog)
        recovered_graph = _semantic_link_graph(recovered, self._catalog)
        return rejected_graph is not None and rejected_graph == recovered_graph

    def _record_recovery_paths(self, data: object) -> None:
        routes = _AnalyticalPlanController._routes_from_paths(data)
        for recovery in self._analytical_recoveries:
            if any(_AnalyticalPlanController._matches(route, recovery.route) for route in routes):
                recovery.path_found = True

    def _record_recovery_recipe(self, arguments: dict, data: object) -> None:
        if arguments.get("recipe") not in _AnalyticalPlanController._ANALYTICAL_RECIPES:
            return
        route = _AnalyticalPlanController._recipe_route(arguments, data)
        if route is None:
            return
        for recovery in self._analytical_recoveries:
            if _AnalyticalPlanController._matches(route, recovery.route):
                recovery.recipe_found = True

    def _clear_recovery(self, arguments: dict) -> None:
        recovery = self._recovery_for(arguments)
        if recovery is not None:
            self._analytical_recoveries.remove(recovery)


def _run_guarded_tool(
    call_id: str,
    name: str,
    arguments: dict,
    outcome: dict,
    trace: Optional[Callable[[str, dict], None]],
) -> dict:
    """Record a controller-blocked tool call without dispatching it to the service."""
    if trace is not None:
        trace("tool_started", {"call_id": call_id, "name": name, "arguments": arguments})
        trace(
            "tool_finished",
            {
                "call_id": call_id,
                "name": name,
                "result": outcome,
                "service_events": [],
                "failure_status": "pending",
            },
        )
    return outcome


def _public_service_event(kind: str, payload: dict) -> dict | None:
    """Return the small, explicitly safe service-event DTO for agent traces.

    Service listeners are trusted diagnostics and can include generated physical
    SQL or result samples.  Agent and Web traces are a public transport: they
    receive only the fields named here, never a copy of a listener payload.
    """
    if kind == "query_abox":
        return {
            "kind": kind,
            "payload": {
                "sql": payload.get("modeled_sql"),
                "rows": payload.get("rows", 0),
                "truncated": bool(payload.get("truncated", False)),
            },
        }
    if kind == "find_ontology_entities":
        return {
            "kind": kind,
            "payload": {
                "query": payload.get("query"),
                "exact": payload.get("exact", 0),
                "cards": len(payload.get("cards") or []),
            },
        }
    if kind == "find_entity_paths":
        return {
            "kind": kind,
            "payload": {
                "a": payload.get("a"),
                "b": payload.get("b"),
                "paths": payload.get("paths", 0),
            },
        }
    if kind == "get_ontology_entity":
        return {"kind": kind, "payload": {"concept": payload.get("concept")}}
    if kind == "get_modeled_sql_recipe":
        return {
            "kind": kind,
            "payload": {
                "recipe": payload.get("recipe"),
                "root_model": payload.get("root_model"),
                "link_path": payload.get("link_path"),
            },
        }
    if kind == "inspect_abox":
        return {
            "kind": kind,
            "payload": {
                "mode": payload.get("mode"),
                "concept": payload.get("concept"),
                "property": payload.get("property"),
                "rows": payload.get("rows"),
                "values_count": payload.get("values_count"),
            },
        }
    if kind == "invoke_action":
        return {
            "kind": kind,
            "payload": {
                "concept": payload.get("concept"),
                "action": payload.get("action"),
                "mode": payload.get("mode"),
                "invocation_id": payload.get("invocation_id"),
                "status": payload.get("status"),
                "effect_state": payload.get("effect_state"),
            },
        }
    return None


def _run_tool(service: OdaService, name: str, arguments: dict) -> dict:
    """Execute one tool; failures are returned as data, never raised."""
    try:
        arguments = normalize_tool_arguments(name, arguments)
        if name == "find_ontology_entities":
            data = service.recall(**arguments)
        elif name == "get_ontology_entity":
            data = service.expand(arguments["concept"], arguments.get("kind"))
        elif name == "get_modeled_sql_recipe":
            link_path = arguments.get("link_path")
            if link_path is None:
                if arguments.get("evidence_plan") is None:
                    data = service.modeled_sql_recipe(arguments["recipe"], arguments["root_model"])
                else:
                    data = service.modeled_sql_recipe(
                        arguments["recipe"], arguments["root_model"], evidence_plan=arguments["evidence_plan"]
                    )
            else:
                if arguments.get("evidence_plan") is None:
                    data = service.modeled_sql_recipe(arguments["recipe"], arguments["root_model"], link_path)
                else:
                    data = service.modeled_sql_recipe(
                        arguments["recipe"], arguments["root_model"], link_path, arguments["evidence_plan"]
                    )
        elif name == "query_abox":
            if arguments.get("preflight_id"):
                data = service.query(None, preflight_id=arguments["preflight_id"])
            else:
                data = service.query(
                    arguments["sql"],
                    arguments.get("parameters", {}),
                    digest=arguments.get("digest", True),
                    include_refs=arguments.get("include_refs", False),
                    mode=arguments.get("mode", "execute"),
                    expected_schema_ver=arguments.get("expected_schema_ver"),
                )
        elif name == "invoke_action":
            with service.admit_tool(name, mode=arguments["mode"]):
                data = service.invoke_public_action(**arguments)
        elif name == "find_entity_paths":
            data = service.relate(
                arguments["concept_a"],
                arguments["concept_b"],
                arguments.get("kind_a"),
                arguments.get("kind_b"),
            )
        elif name == "find_properties":
            data = service.find_properties(arguments["property"])
        elif name == "list_ontology_entities":
            data = service.list_ontology_entities(arguments.get("domain"), arguments.get("kind"))
            if arguments.get("include_domains"):
                data = {**data, **service.domains()}
        elif name == "inspect_abox":
            mode = arguments["mode"]
            if mode == "sample":
                data = service.sample(arguments["concept"], arguments.get("limit", 5))
            elif mode == "stats":
                data = service.profile_property_stats(arguments["concept"], arguments.get("property"))
            elif mode == "values":
                data = service.profile_property_values(
                    arguments["concept"],
                    arguments.get("property"),
                    arguments.get("limit", 50),
                )
            else:
                return {
                    "ok": False,
                    "error": {
                        "code": "validation_error",
                        "message": "inspect_abox mode must be one of sample, stats, values",
                        "hint": repair_hint(name, "validation_error", "mode must be one of sample, stats, values"),
                    },
                }
        else:
            hint = repair_hint(name, "unknown_concept", f"unknown tool {name!r}")
            return {
                "ok": False,
                "error": {
                    "code": "unknown_concept",
                    "message": f"unknown tool {name!r}",
                    "hint": hint,
                },
            }
        return {"ok": True, "data": data}
    except OdaError as exc:
        hint = exc.hint or repair_hint(name, exc.code, exc.message)
        error = error_payload(exc.code, exc.message, hint, exc.details)
        return {
            "ok": False,
            "error": error,
        }
    except KeyError as exc:
        field = str(exc.args[0]) if exc.args else "unknown"
        message = f"missing required argument {field!r}"
        return {
            "ok": False,
            "error": {
                "code": "validation_error",
                "message": message,
                "hint": repair_hint(name, "validation_error", message),
            },
        }
    except ValidationError as exc:
        details = [
            f"{'.'.join(str(p) for p in e['loc']) or '<root>'}: {e['msg']}"
            for e in exc.errors()
        ]
        hint = _validation_hint(name, details)
        error = {"code": "validation_error", "message": "; ".join(details)}
        if hint:
            error["hint"] = hint
        return {
            "ok": False,
            "error": error,
        }
    except Exception:  # noqa: BLE001 - the model should see failures as data
        logger.exception("tool %s failed", name)
        return {
            "ok": False,
            "error": {"code": "internal_error", "message": "internal error"},
        }


def _validation_hint(name: str, details: list[str]) -> Optional[str]:
    return repair_hint(name, "validation_error", "; ".join(details))


def _run_traced_tool(
    service: OdaService,
    call_id: str,
    name: str,
    arguments: dict,
    trace: Optional[Callable[[str, dict], None]],
    trace_arguments: dict | None = None,
) -> dict:
    """Run one tool with a correlated, invocation-scoped trace lifecycle."""
    if trace is not None:
        trace(
            "tool_started",
            {"call_id": call_id, "name": name, "arguments": trace_arguments or arguments},
        )

    service_events: list[dict] = []

    def collect(kind: str, payload: dict) -> None:
        event = _public_service_event(kind, payload)
        if event is not None:
            service_events.append(event)

    with service.trace_listener(collect):
        outcome = _run_tool(service, name, arguments)
    if trace is not None:
        payload = {
            "call_id": call_id,
            "name": name,
            "result": outcome,
            "service_events": service_events,
        }
        if not outcome.get("ok"):
            payload["failure_status"] = "pending"
        trace(
            "tool_finished",
            payload,
        )
    return outcome


def _trace_json_value(value: Any) -> Any:
    """Decode JSON strings for display without changing the LLM payload."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def _trace_messages(messages: list[dict]) -> tuple[list[dict], int]:
    """Return a display-safe LLM history with system prompts removed."""
    visible: list[dict] = []
    system_messages_omitted = 0
    for message in messages:
        role = message.get("role")
        if role == "system":
            system_messages_omitted += 1
            continue
        rendered: dict[str, Any] = {"role": role}
        if "content" in message:
            content = message.get("content")
            rendered["content"] = (
                _trace_json_value(content) if role == "tool" else content
            )
        if message.get("tool_call_id") is not None:
            rendered["tool_call_id"] = message["tool_call_id"]
        if message.get("tool_calls"):
            calls: list[dict] = []
            for call in message["tool_calls"]:
                function = call.get("function") or {}
                calls.append(
                    {
                        "id": call.get("id"),
                        "type": call.get("type"),
                        "function": {
                            "name": function.get("name"),
                            "arguments": _trace_json_value(
                                function.get("arguments")
                            ),
                        },
                    }
                )
            rendered["tool_calls"] = calls
        visible.append(rendered)
    return visible, system_messages_omitted


def _complete_turn(
    service: OdaService,
    chat: ChatClient,
    messages: list[dict],
    max_turns: int,
    trace: Optional[Callable[[str, dict], None]] = None,
    outcome: Optional[dict] = None,
    attempts: Optional[list] = None,
    max_parallel_tools: Optional[int] = None,
    require_final_evidence: bool = True,
) -> str:
    """Run the tool loop over *messages* until the model answers directly."""
    if max_parallel_tools is None:
        max_parallel_tools = DEFAULT_CONFIG.agent.max_parallel_tools
    failed_tools: list[dict[str, Any]] = []
    successful_query = False
    complete_evidence_ids: set[str] = set()
    complete_evidence_sql: dict[str, str] = {}
    row_list_requested = _explicit_row_list_request(messages)
    row_lookup_sort_requested = row_list_requested and not _explicit_ranked_request(messages)
    selected_final_evidence: str | None = None
    partial_rows: list[dict] = []
    marker_turn_pending = False
    marker_retries_remaining = 1
    extension_failures = 0
    repair_controller = _RepairController(
        getattr(service, "semantic_catalog", None), row_list_requested=row_lookup_sort_requested
    )
    preflight_controller = _QueryPreflightController()
    final_preflight_execution_controller = _FinalPreflightExecutionController()
    truncation_controller = _TruncationController()
    analytical_plan_controller = _AnalyticalPlanController(
        getattr(service, "semantic_catalog", None), row_list_requested=row_lookup_sort_requested
    )

    def finish_with_outcome(kind: str) -> None:
        if trace is not None and selected_final_evidence is None:
            trace("final_evidence_missing", {"outcome": kind})
        if trace is None or not failed_tools:
            return
        status = "recovered" if kind in {"answer", "answer_after_turn_budget", "clarify", "wound_down"} else "fatal"
        trace(
            "trace_status",
            {
                "outcome": kind,
                "tools": [
                    {
                        **tool,
                        "status": status,
                    }
                    for tool in failed_tools
                ],
            },
        )

    def finish_incomplete_evidence() -> str:
        if outcome is not None:
            outcome["kind"] = "incomplete_evidence"
        finish_with_outcome("incomplete_evidence")
        return _INCOMPLETE_EVIDENCE_RESPONSE

    def finish_missing_final_evidence() -> str:
        if outcome is not None:
            outcome["kind"] = "incomplete_evidence"
        finish_with_outcome("incomplete_evidence")
        if partial_rows:
            return (
                _MISSING_FINAL_EVIDENCE_RESPONSE
                + " Partial query rows (unverified as the final answer): "
                + json.dumps(partial_rows, ensure_ascii=False, default=str)
            )
        return _MISSING_FINAL_EVIDENCE_RESPONSE

    def eligible_final_evidence_ids() -> list[str]:
        return sorted(
            call_id for call_id in complete_evidence_ids
            if not (
                row_list_requested
                and _scalar_aggregate_query(complete_evidence_sql.get(call_id))
            )
        )

    def final_evidence_directive() -> str:
        eligible_ids = eligible_final_evidence_ids()
        if not eligible_ids:
            return (
                "No successful row-list query is eligible as final evidence. "
                "A scalar aggregate such as COUNT(*) may be exploratory, "
                "but cannot answer a request to list records."
            )
        ids = ", ".join(eligible_ids)
        return (
            "Call submit_final_evidence with the call_id of one successful complete "
            f"query_abox execution. Valid execution tool call IDs: {ids}. "
            "These are tool call IDs, not preflight_id values."
        )

    def finish_incomplete_analytical_recovery() -> str:
        if outcome is not None:
            outcome["kind"] = "incomplete_evidence"
        finish_with_outcome("incomplete_evidence")
        return _INCOMPLETE_ANALYTICAL_RECOVERY_RESPONSE

    final_regular_turn = max_turns - 1
    final_recovery_turn = final_regular_turn + _TRUNCATION_RECOVERY_TURNS

    def finish_turn_budget() -> str:
        if require_final_evidence and successful_query and selected_final_evidence is None:
            return finish_missing_final_evidence()
        messages.append({"role": "user", "content": WIND_DOWN_PROMPT})
        try:
            final = chat.complete(messages, [])
        except OdaError as exc:
            if outcome is not None:
                outcome["kind"] = "chat_error"
            finish_with_outcome("chat_error")
            return f"[chat error] {exc.message}"
        kind = "answer_after_turn_budget" if successful_query else "wound_down"
        if outcome is not None:
            outcome["kind"] = kind
        finish_with_outcome(kind)
        return final.content or "[no answer produced]"

    for turn in range(max_turns + _TRUNCATION_RECOVERY_TURNS + 5):
        analytical_recovery_directive = (
            repair_controller.next_analytical_plan_recovery_directive()
            if selected_final_evidence is None else None
        )
        if analytical_recovery_directive is not None:
            if eligible_final_evidence_ids():
                analytical_recovery_directive = (
                    "A prior complete query_abox execution is available. If it fully answers "
                    "the original question, select it as final evidence now. "
                    f"{final_evidence_directive()} Otherwise, continue recovery: "
                    + analytical_recovery_directive
                )
            messages.append({"role": "user", "content": analytical_recovery_directive})
        if trace is not None:
            trace_messages, system_messages_omitted = _trace_messages(messages)
            trace(
                "chat_request",
                {
                    "message_count": len(messages),
                    "visible_message_count": len(trace_messages),
                    "system_messages_omitted": system_messages_omitted,
                    "estimated_tokens": len(
                        json.dumps(messages, ensure_ascii=False, default=str)
                    )
                    // 4,
                    "messages": trace_messages,
                },
            )
        try:
            result = chat.complete(messages, AGENT_TOOL_SPECS)
        except OdaError as exc:
            if outcome is not None:
                outcome["kind"] = "chat_error"
            finish_with_outcome("chat_error")
            return f"[chat error] {exc.message}"
        if not result.tool_calls:
            content = (result.content or "").strip()
            if final_preflight_execution_controller.pending:
                final_preflight_execution_controller.clear()
                return finish_turn_budget()
            if (
                selected_final_evidence is None
                and repair_controller.analytical_plan_recovery_task() is not None
            ):
                return finish_incomplete_analytical_recovery()
            if truncation_controller.pending and turn < final_recovery_turn:
                messages.append({
                    "role": "user",
                    "content": (
                        "The last executed evidence result was truncated. Do not answer from incomplete rows; "
                        "run a bounded aggregate, ranking, or segment-identification query first."
                    ),
                })
                continue
            if truncation_controller.pending:
                return finish_incomplete_evidence()
            if content.startswith("[clarify]"):
                if outcome is not None:
                    outcome["kind"] = "clarify"
                finish_with_outcome("clarify")
                return content[len("[clarify]"):].strip()
            if require_final_evidence and successful_query and selected_final_evidence is None:
                return finish_missing_final_evidence()
            if outcome is not None:
                outcome["kind"] = "answer"
            finish_with_outcome("answer")
            return result.content or ""
        if trace is not None:
            trace(
                "llm_tool_calls",
                {
                    "calls": [
                        {
                            "id": tc["id"],
                            "name": tc["function"]["name"],
                            "arguments": _trace_json_value(
                                tc["function"]["arguments"]
                            ),
                        }
                        for tc in result.tool_calls
                    ]
                },
            )
        assistant = {"role": "assistant", "content": result.content}
        if result.tool_calls:
            assistant["tool_calls"] = [
                {
                    "id": tc["id"],
                    "type": "function",
                    "function": {
                        "name": tc["function"]["name"],
                        "arguments": tc["function"]["arguments"],
                    },
                }
                for tc in result.tool_calls
            ]
        messages.append(assistant)
        parsed = []
        for tc in result.tool_calls:
            name = tc["function"]["name"]
            try:
                arguments = json.loads(tc["function"]["arguments"] or "{}")
            except json.JSONDecodeError:
                arguments = {}
            parsed.append((tc["id"], name, arguments))

        guarded: list[tuple[str, str, dict, dict]] = []
        runnable: list[tuple[str, str, dict]] = []
        authored_by_route: dict[int, dict] = {}
        semantic_by_route: dict[int, dict] = {}
        batch_has_query = any(name == "query_abox" for _, name, _ in parsed)
        for call_id, name, arguments in parsed:
            if marker_turn_pending and name != "submit_final_evidence":
                guarded.append((call_id, name, arguments, {"ok": False, "error": {
                    "code": "repair_guard", "message": "select one complete final evidence call before answering"
                }}))
                continue
            if name == "submit_final_evidence":
                evidence_id = arguments.get("call_id")
                shape_mismatch = (
                    row_list_requested
                    and isinstance(evidence_id, str)
                    and _scalar_aggregate_query(complete_evidence_sql.get(evidence_id))
                )
                valid = (
                    not batch_has_query
                    and isinstance(evidence_id, str)
                    and evidence_id in complete_evidence_ids
                    and not shape_mismatch
                    and selected_final_evidence is None
                )
                if valid:
                    selected_final_evidence = evidence_id
                error_message = (
                    "Final evidence for a row-list request cannot be a scalar aggregate query."
                    if shape_mismatch
                    else "Final evidence must identify one successful complete query_abox execution."
                )
                if not valid:
                    error_message += " " + final_evidence_directive()
                guarded.append(
                    (
                        call_id,
                        name,
                        arguments,
                        {"ok": True, "data": {"call_id": evidence_id}}
                        if valid
                        else {"ok": False, "error": {"code": "validation_error", "message": error_message}},
                    )
                )
                continue
            routed_arguments = preflight_controller.route(name, arguments)
            authored_by_route[id(routed_arguments)] = arguments
            semantic_by_route[id(routed_arguments)] = preflight_controller.semantic_arguments(routed_arguments, arguments)
            final_preflight_outcome = final_preflight_execution_controller.guard(
                name, arguments
            )
            if final_preflight_outcome is not None:
                guarded.append((call_id, name, routed_arguments, final_preflight_outcome))
                continue
            guarded_outcome = repair_controller.guard(name, arguments)
            if guarded_outcome is not None:
                guarded.append((call_id, name, routed_arguments, guarded_outcome))
                continue
            plan_outcome = analytical_plan_controller.guard(name, arguments)
            if plan_outcome is not None:
                if (
                    name == "query_abox"
                    and (plan_outcome.get("error", {}).get("details") or {}).get("repair_class")
                    == "analytical_plan_required"
                ):
                    repair_controller.open_analytical_plan_recovery(arguments)
                guarded.append((call_id, name, arguments, plan_outcome))
                continue
            runnable.append((call_id, name, routed_arguments))

        order = {call_id: i for i, (call_id, _, _) in enumerate(parsed)}
        if len(runnable) == 1:
            outcomes = [
                (
                    call_id,
                    name,
                    args,
                    _run_traced_tool(
                        service, call_id, name, args, trace,
                        semantic_by_route[id(args)] if "preflight_id" in args else None,
                    ),
                )
                for call_id, name, args in runnable
            ]
        elif runnable:
            with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(len(runnable), max_parallel_tools)
            ) as pool:
                future_map = {
                    pool.submit(
                        _run_traced_tool, service, call_id, name, args, trace,
                        semantic_by_route[id(args)] if "preflight_id" in args else None,
                    ): (call_id, name, args) for call_id, name, args in runnable
                }
                outcomes = []
                for future in concurrent.futures.as_completed(future_map):
                    call_id, name, args = future_map[future]
                    outcomes.append((call_id, name, args, future.result()))
        else:
            outcomes = []

        outcomes.extend(
            (call_id, name, arguments, _run_guarded_tool(call_id, name, arguments, outcome, trace))
            for call_id, name, arguments, outcome in guarded
        )

        outcomes.sort(key=lambda item: order[item[0]])

        extension_status = final_preflight_execution_controller.finish_extension_batch(outcomes)
        if extension_status is not None:
            final_recovery_turn += 1

        for call_id, name, arguments, tool_outcome in outcomes:
            if name == "submit_final_evidence" and tool_outcome.get("ok") and trace is not None:
                trace("final_evidence_query", {"call_id": arguments["call_id"]})
            authored_arguments = authored_by_route.get(id(arguments), arguments)
            semantic_arguments = (
                arguments if arguments.get("mode") == "validate"
                else semantic_by_route.get(id(arguments), authored_arguments)
            )
            preflight_controller.observe(
                name,
                semantic_arguments,
                tool_outcome,
            )
            if turn >= final_regular_turn:
                final_preflight_execution_controller.observe(name, semantic_arguments, tool_outcome)
                if (
                    name == "query_abox"
                    and semantic_arguments.get("mode") == "validate"
                    and tool_outcome.get("ok")
                ):
                    complete_evidence_ids.clear()
                    complete_evidence_sql.clear()
                    selected_final_evidence = None
            truncation_controller.observe(name, semantic_arguments, tool_outcome)
            analytical_plan_controller.observe(name, semantic_arguments, tool_outcome)
            repair_controller.observe(name, semantic_arguments, tool_outcome)
            if (
                name == "query_abox"
                and arguments.get("mode", "execute") == "execute"
                and tool_outcome.get("ok") is True
                and not requires_truncation_recovery(
                    semantic_arguments.get("sql"), tool_outcome.get("data")
                )
            ):
                successful_query = True
                complete_evidence_ids.add(call_id)
                sql = semantic_arguments.get("sql")
                if isinstance(sql, str):
                    complete_evidence_sql[call_id] = sql
                items = (tool_outcome.get("data") or {}).get("items")
                if isinstance(items, list):
                    partial_rows = [item for item in items[:3] if isinstance(item, dict)]
            if not tool_outcome.get("ok"):
                error = tool_outcome.get("error") or {}
                details = error.get("details") if isinstance(error, dict) else None
                failed = {
                    "call_id": call_id,
                    "name": name,
                    "error_code": error.get("code", "failed"),
                }
                if isinstance(details, dict) and isinstance(details.get("repair_class"), str):
                    failed["repair_class"] = details["repair_class"]
                failed_tools.append(failed)
            if attempts is not None:
                error = tool_outcome.get("error") or {}
                details = error.get("details") if isinstance(error, dict) else None
                attempt = {
                    "tool": name,
                    "arguments": arguments,
                    "ok": tool_outcome.get("ok"),
                    "error_code": error.get("code"),
                }
                if isinstance(details, dict) and isinstance(details.get("repair_class"), str):
                    attempt["repair_class"] = details["repair_class"]
                attempts.append(attempt)
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(
                        tool_outcome, ensure_ascii=False, default=str
                    ),
                }
            )
        if turn >= final_regular_turn:
            if marker_turn_pending:
                if (
                    selected_final_evidence is None
                    and marker_retries_remaining > 0
                    and any(name == "submit_final_evidence" for _, name, _ in parsed)
                ):
                    marker_retries_remaining -= 1
                    messages.append({"role": "user", "content": final_evidence_directive()})
                    continue
                return finish_turn_budget()
            if extension_status == "backend_failed" and extension_failures < 1:
                extension_failures += 1
                messages.append({"role": "user", "content": final_preflight_execution_controller.directive()})
                continue
            if extension_status == "authorization_rejected":
                messages.append({"role": "user", "content": "The preflight authorization was rejected. Preflight the exact SQL again before execution."})
                continue
            if (
                final_preflight_execution_controller.pending
                and extension_status != "backend_failed"
            ):
                messages.append(
                    {"role": "user", "content": final_preflight_execution_controller.directive()}
                )
                continue
            if truncation_controller.pending and turn < final_recovery_turn:
                continue
            if (
                selected_final_evidence is None
                and repair_controller.analytical_plan_recovery_task() is not None
            ):
                return finish_incomplete_analytical_recovery()
            if truncation_controller.pending:
                return finish_incomplete_evidence()
            if require_final_evidence and successful_query and selected_final_evidence is None:
                marker_turn_pending = True
                messages.append({"role": "user", "content": final_evidence_directive()})
                continue
            return finish_turn_budget()
    if require_final_evidence and successful_query and selected_final_evidence is None:
        return finish_missing_final_evidence()
    if outcome is not None:
        outcome["kind"] = "exhausted"
    finish_with_outcome("exhausted")
    return "max turns reached without a final answer"
