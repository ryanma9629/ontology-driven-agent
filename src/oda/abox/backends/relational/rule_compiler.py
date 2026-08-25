"""Native relational execution for the deliberately narrow set-only RulePlan subset."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from ....errors import OdaError
from ....rules.evaluator import RuleBudget, RuleMatch, RuleStepResult
from ....rules.plan import DependencyRuleNode, QueryNode, RulePlan, SetNode
from .compiler import CompiledQuery, build_query


class RelationalRulePlanOptimizer:
    """Compose compatible single-key query membership sets in one SQL statement.

    Query and evidence semantics remain owned by the fallback evaluator.  This
    adapter intentionally handles only a final set operation over ordinary,
    unscoped query nodes, which has no result values or evidence to preserve.
    """

    name = "relational"

    def __init__(self, tbox: Any, engine: sa.Engine) -> None:
        self._tbox = tbox
        self._engine = engine

    def supports(self, plan: RulePlan, *, include_evidence: bool) -> bool:
        if include_evidence or len(plan.subject_key_parts) != 1:
            return False
        if plan.assessed_step not in (None, plan.result_step):
            return False
        by_id = {node.id: node for node in plan.nodes}
        result = by_id.get(plan.result_step)
        if not isinstance(result, SetNode):
            return False
        if any(isinstance(node, DependencyRuleNode) for node in plan.nodes):
            return False
        if any(not isinstance(node, (QueryNode, SetNode)) for node in plan.nodes):
            return False
        if not self._is_flat_query_set(result, plan.nodes, by_id):
            return False
        return all(self._query_is_eligible(node, plan) for node in plan.nodes if isinstance(node, QueryNode))

    def execute(self, plan: RulePlan, budget: RuleBudget) -> RuleStepResult:
        if not self.supports(plan, include_evidence=False):
            raise OdaError(
                "rule_evaluation_incomplete",
                "relational optimizer received an unsupported Rule plan",
                details={"rule": plan.rule},
            )

        by_id = {node.id: node for node in plan.nodes}
        compiled = {
            node.id: self._compile_key_query(node, plan)
            for node in plan.nodes
            if isinstance(node, QueryNode)
        }
        if any(query.truncated or query.traverse_plans for query in compiled.values()):
            raise OdaError(
                "rule_evaluation_incomplete",
                "relational optimizer cannot safely execute a truncated or deferred Rule query",
                details={"rule": plan.rule},
            )

        ctes = {
            step_id: query.statement.limit(None).offset(None).cte(step_id)
            for step_id, query in compiled.items()
        }
        composed = {
            node.id: self._compose(node.id, by_id, ctes, {})
            for node in plan.nodes
        }
        values: list[Any] = []
        with self._engine.connect() as connection:
            for node in plan.nodes:
                remaining = budget.maximum - budget.used
                node_statement = composed[node.id].subquery(f"{node.id}_rows")
                probe_statement = sa.select(node_statement.c.subject_key).limit(
                    remaining + 1
                )
                node_values = list(connection.execute(probe_statement).scalars())
                self._account_rows(
                    budget,
                    len(node_values),
                    plan,
                    node.id,
                )
                if node.id == plan.result_step:
                    values = node_values
        part = plan.subject_key_parts[0]
        records = {
            ((part, value),): RuleMatch({part: value}, {}, ())
            for value in values
        }
        return RuleStepResult(records=records, assessed=set(records), complete=True)

    @staticmethod
    def _account_rows(
        budget: RuleBudget,
        count: int,
        plan: RulePlan,
        step: str,
    ) -> None:
        if budget.used + count > budget.maximum:
            raise OdaError(
                "rule_evaluation_incomplete",
                "Rule plan exceeded the cumulative intermediate row budget",
                details={"rule": plan.rule, "rule_step": step, "reason": "intermediate_rows"},
            )
        budget.used += count

    @staticmethod
    def _is_flat_query_set(
        result: SetNode,
        nodes: tuple[QueryNode | DependencyRuleNode | SetNode, ...],
        by_id: dict[str, Any],
    ) -> bool:
        """Accept only a final operator directly over every query step.

        Nested or reused set branches require dialect-specific compound-select
        grouping.  They remain fully supported by the backend-neutral
        evaluator, so decline them here before opening a database connection.
        """
        return (
            all(isinstance(by_id.get(step_id), QueryNode) for step_id in result.inputs)
            and all(isinstance(node, QueryNode) or node is result for node in nodes)
        )

    def _query_is_eligible(self, node: QueryNode, plan: RulePlan) -> bool:
        key_path = plan.result_binding.subject_key.get(plan.subject_key_parts[0])
        query = node.query
        if key_path is None or "." in key_path:
            return False
        if (
            query.offset
            or query.traverse
            or query.group_by
            or query.aggregate
            or query.having
            or query.top_n
            or query.compare
        ):
            return False
        try:
            compiled = self._compile_key_query(node, plan)
        except Exception:  # compilation must never cause an unsafe native attempt
            return False
        return not compiled.truncated and not compiled.traverse_plans

    def _compile_key_query(self, node: QueryNode, plan: RulePlan) -> CompiledQuery:
        key_path = plan.result_binding.subject_key[plan.subject_key_parts[0]]
        query = node.query.model_copy(update={"project": [key_path], "traverse": []})
        return build_query(self._tbox, query, include_refs=False)

    def _compose(
        self,
        step_id: str,
        by_id: dict[str, Any],
        ctes: dict[str, sa.CTE],
        memo: dict[str, sa.CompoundSelect | sa.Select],
    ) -> sa.CompoundSelect | sa.Select:
        existing = memo.get(step_id)
        if existing is not None:
            return existing
        node = by_id[step_id]
        if isinstance(node, QueryNode):
            # A Rule Query's limit is a transport page size; the fallback
            # exhausts every page.  Remove it before set composition and put
            # the sole native row bound on the final composed statement.
            composed: sa.CompoundSelect | sa.Select = sa.select(
                ctes[node.id].c.o0.label("subject_key")
            )
        else:
            assert isinstance(node, SetNode)
            members = [
                self._compose(input_id, by_id, ctes, memo)
                for input_id in node.inputs
            ]
            if node.operator == "all_of":
                composed = sa.intersect(*members)
            elif node.operator == "any_of":
                composed = sa.union(*members)
            else:
                composed = sa.except_(*members)
        memo[step_id] = composed
        return composed


__all__ = ["RelationalRulePlanOptimizer"]
