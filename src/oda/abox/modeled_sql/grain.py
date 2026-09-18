"""Proof helpers for aggregate grain validation over semantic query scopes."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from sqlglot import exp


@dataclass(frozen=True)
class RootGroupProof:
    """A root measure occurs at most once for each complete Key and group tuple."""

    measure_label: str
    key_labels: frozenset[str]
    group_labels: frozenset[str]


@dataclass(frozen=True)
class GrainProjection:
    label: str
    source_alias: str | None
    property_name: str | None


def derive_root_group_proofs(
    projections: tuple[GrainProjection, ...],
    *,
    root_alias: str,
    root_key_properties: frozenset[str] | None,
    has_distinct_or_group: bool,
    grouping_sources: tuple[tuple[str, str] | None, ...],
    inherited_proofs: tuple[RootGroupProof, ...],
    has_joins: bool,
) -> tuple[RootGroupProof, ...]:
    """Retain only Key × group proofs justified by direct public projections."""
    if any(projection.source_alias is None or projection.property_name is None for projection in projections):
        return ()
    if root_key_properties is None:
        if has_joins or any(projection.source_alias != root_alias for projection in projections):
            return ()
        renamed = {projection.property_name: projection.label for projection in projections}
        return tuple(
            RootGroupProof(
                renamed[proof.measure_label],
                frozenset(renamed[label] for label in proof.key_labels),
                frozenset(renamed[label] for label in proof.group_labels),
            )
            for proof in inherited_proofs
            if {proof.measure_label, *proof.key_labels, *proof.group_labels} <= renamed.keys()
        )
    if not has_distinct_or_group:
        return ()
    projected_sources = {
        (projection.source_alias, projection.property_name)
        for projection in projections
    }
    if any(source is None or source not in projected_sources for source in grouping_sources):
        return ()
    projected_key_properties = frozenset(
        projection.property_name
        for projection in projections
        if projection.source_alias == root_alias and projection.property_name in root_key_properties
    )
    if projected_key_properties != root_key_properties:
        return ()
    key_labels = frozenset(
        projection.label
        for projection in projections
        if projection.source_alias == root_alias and projection.property_name in root_key_properties
    )
    group_labels = frozenset(
        projection.label for projection in projections if projection.source_alias != root_alias
    )
    return tuple(
        RootGroupProof(projection.label, key_labels, group_labels)
        for projection in projections
        if projection.source_alias == root_alias and projection.property_name not in root_key_properties
    )


def root_group_proof_covers(
    proofs: tuple[RootGroupProof, ...],
    *,
    measure_label: str,
    grouped_labels: frozenset[str],
) -> bool:
    return any(
        proof.measure_label == measure_label and proof.group_labels <= grouped_labels
        for proof in proofs
    )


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
