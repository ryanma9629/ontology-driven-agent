"""Proof helpers for aggregate grain validation over semantic query scopes."""

from __future__ import annotations

from collections import deque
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


@dataclass(frozen=True)
class GrainLink:
    source_id: str
    target_id: str
    forward_label: str | None
    backward_label: str | None
    forward_many: bool
    backward_many: bool
    unknown_multiplicity: bool = False


@dataclass(frozen=True)
class GrainColumn:
    source_alias: str
    property_name: str


@dataclass(frozen=True)
class GrainSource:
    relation_id: str
    alias: str
    public_key: frozenset[str]
    hidden_key: tuple[str, ...]
    fanout_columns: frozenset[str]
    root_group_proofs: tuple[RootGroupProof, ...]


@dataclass(frozen=True)
class AggregateGrainInput:
    aggregate: exp.AggFunc
    columns: tuple[GrainColumn, ...]
    sources: tuple[GrainSource, ...]
    root: GrainSource
    distinct_columns: tuple[GrainColumn, ...] | None
    direct_measure: GrainColumn | None
    grouped_columns: frozenset[GrainColumn]
    links: tuple[GrainLink, ...]
    has_joins: bool
    allows_internal_exploration_keys: bool


@dataclass(frozen=True)
class GrainOutput:
    label: str
    columns: tuple[GrainColumn, ...]
    has_aggregate: bool


def projected_fanout_columns(
    outputs: tuple[GrainOutput, ...],
    projections: tuple[GrainProjection, ...],
    sources: tuple[GrainSource, ...],
    links: tuple[GrainLink, ...],
    *,
    has_distinct: bool,
    grouping_sources: tuple[tuple[str, str] | None, ...] | None,
) -> frozenset[str]:
    """Propagate unsafe measure lineage unless a complete source Key is restored."""
    restored = {
        source.relation_id
        for source in sources
        if projection_restores_root_key_grain(
            projections,
            root_alias=source.alias,
            root_key=source.public_key,
            has_distinct=has_distinct,
            grouping_sources=grouping_sources,
        )
    }
    by_alias = {source.alias: source for source in sources}
    expansion = {source.relation_id: first_fanout_path(source.relation_id, links) for source in sources}
    return frozenset(
        output.label
        for output in outputs
        if not output.has_aggregate
        if any(
            (source := by_alias.get(column.source_alias)) is not None
            and (
                column.property_name in source.fanout_columns
                or (source.relation_id not in restored and expansion[source.relation_id] is not None)
            )
            for column in output.columns
        )
    )


def aggregate_fanout_source(facts: AggregateGrainInput) -> GrainSource | None:
    """Return the first unproven measure source, or None for a safe aggregate."""
    distinct = facts.distinct_columns
    if distinct:
        names = tuple(column.property_name for column in distinct)
        if all(column.source_alias == facts.root.alias for column in distinct):
            hidden = facts.root.hidden_key
            if names in (hidden, tuple(key.removeprefix("__oda_") for key in hidden)):
                return None
        if len(facts.sources) == 1:
            source = facts.sources[0]
            if (
                source.public_key
                and len(names) == len(source.public_key)
                and frozenset(names) == source.public_key
                and all(column.source_alias == source.alias for column in distinct)
            ):
                return None
    measure = facts.direct_measure
    if measure is not None and len(facts.sources) == 1 and not facts.has_joins:
        source = facts.sources[0]
        if measure.source_alias == source.alias and root_group_proof_covers(
            source.root_group_proofs,
            measure_label=measure.property_name,
            grouped_labels=frozenset(
                column.property_name for column in facts.grouped_columns
                if column.source_alias == source.alias
            ),
        ):
            return None
    by_alias = {source.alias: source for source in facts.sources}
    for column in facts.columns:
        source = by_alias.get(column.source_alias)
        if source is not None and column.property_name in source.fanout_columns:
            return source
    if len(facts.sources) == 1 and is_duplicate_insensitive_extrema(
        facts.aggregate,
        measure_alias=facts.sources[0].alias,
        column_aliases=(column.source_alias for column in facts.columns),
    ):
        return None
    if not facts.sources:
        return None
    if facts.allows_internal_exploration_keys and all(
        source.relation_id != facts.root.relation_id for source in facts.sources
    ):
        return None
    for source in facts.sources:
        if first_fanout_path(source.relation_id, facts.links) is not None:
            return source
    return None


def first_fanout_path(source_id: str, links: tuple[GrainLink, ...]) -> tuple[str, ...] | None:
    """Find the shortest validated Link route that may expand a source Key."""
    pending = deque([(source_id, ())])
    visited = {source_id}
    while pending:
        relation_id, path = pending.popleft()
        for link in links:
            if relation_id == link.source_id:
                neighbor, label, many = link.target_id, link.forward_label, link.forward_many
            elif relation_id == link.target_id:
                neighbor, label, many = link.source_id, link.backward_label, link.backward_many
            else:
                continue
            if neighbor in visited:
                continue
            if link.unknown_multiplicity:
                return ()
            next_path = (*path, label) if label else path
            if many:
                return next_path
            visited.add(neighbor)
            pending.append((neighbor, next_path))
    return None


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


def projection_restores_root_key_grain(
    projections: tuple[GrainProjection, ...],
    *,
    root_alias: str,
    root_key: frozenset[str],
    has_distinct: bool,
    grouping_sources: tuple[tuple[str, str] | None, ...] | None,
) -> bool:
    """Prove that a Derived Relation has at most one row per complete root Key."""
    if not root_key or not (has_distinct or grouping_sources is not None):
        return False
    if any(projection.source_alias != root_alias or projection.property_name is None for projection in projections):
        return False
    projected = frozenset(projection.property_name for projection in projections)
    if not root_key <= projected:
        return False
    if grouping_sources is None:
        return True
    return all(source is not None and source[0] == root_alias for source in grouping_sources) and root_key <= {
        source[1] for source in grouping_sources if source is not None
    }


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
