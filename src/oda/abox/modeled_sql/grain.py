"""Proof helpers for aggregate grain validation over semantic query scopes."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from sqlglot import exp


def is_duplicate_insensitive_extrema(
    aggregate: exp.AggFunc,
    *,
    measure_alias: str,
    column_aliases: Iterable[str],
) -> bool:
    """Whether repeated values from one source leave this aggregate unchanged."""
    return isinstance(aggregate, (exp.Min, exp.Max)) and set(column_aliases) == {measure_alias}


def key_is_bound_to_single_values(
    where: exp.Where | None,
    *,
    relation_alias: str,
    key_properties: Iterable[str],
    column_table_key: Callable[[exp.Column], str],
    column_name_key: Callable[[exp.Column], str],
) -> bool:
    """Prove a public Key is constrained by literal or named-parameter equality.

    Only direct ``AND`` conjunctions are a proof.  Ranges, IN lists, expressions,
    and non-Key Properties deliberately remain unproven.
    """
    if where is None or not isinstance(where.this, exp.Expression):
        return False
    bound: set[str] = set()
    for term in _and_terms(where.this):
        if not isinstance(term, exp.EQ):
            continue
        if _is_bound_key_column(
            term.this,
            term.expression,
            relation_alias,
            column_table_key,
            column_name_key,
        ):
            bound.add(column_name_key(term.this))
        elif _is_bound_key_column(
            term.expression,
            term.this,
            relation_alias,
            column_table_key,
            column_name_key,
        ):
            bound.add(column_name_key(term.expression))
    return set(key_properties) <= bound


def _and_terms(expression: exp.Expression) -> tuple[exp.Expression, ...]:
    if isinstance(expression, exp.Paren):
        return _and_terms(expression.this)
    if isinstance(expression, exp.And):
        return (*_and_terms(expression.this), *_and_terms(expression.expression))
    return (expression,)


def _is_bound_key_column(
    column: exp.Expression,
    value: exp.Expression,
    relation_alias: str,
    column_table_key: Callable[[exp.Column], str],
    column_name_key: Callable[[exp.Column], str],
) -> bool:
    return (
        isinstance(column, exp.Column)
        and column_table_key(column) == relation_alias
        and bool(column_name_key(column))
        and isinstance(value, (exp.Literal, exp.Placeholder))
    )
