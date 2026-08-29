"""Compile validated T-Box snapshots into immutable Modeled SQL metadata.

The catalog is deliberately a derived, in-memory object.  It holds the sole
relationship vocabulary consumed by later Modeled SQL validation and rewrite
steps; it is not an additional authoring language or persisted schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from ...errors import OdaError
from ...tbox.model import LinkDef, LinkPair, ObjectType, PropertyDef, TBox


@dataclass(frozen=True)
class SemanticColumn:
    """One generated model column, retaining only trusted T-Box mapping data."""

    name: str
    type: str
    source: str
    description: str
    enum_values: tuple[str, ...] | None = None


@dataclass(frozen=True)
class SemanticModel:
    """One Object Type as a queryable semantic relation."""

    name: str
    source: str
    key_columns: tuple[str, ...]
    title: str | None
    columns: tuple[SemanticColumn, ...]
    hidden: tuple[SemanticColumn, ...]

    @property
    def hidden_columns(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.hidden)

    def column(self, name: str) -> SemanticColumn:
        for column in self.columns:
            if column.name == name:
                return column
        raise OdaError("unknown_concept", f"unknown public property {self.name}.{name}")


@dataclass(frozen=True)
class Navigation:
    """A named semantic role from one Model to another."""

    name: str
    source_model: str
    target_model: str
    description: str
    aliases: tuple[str, ...]
    is_inverse: bool
    inverse_name: str | None
    cardinality: str | None
    targets_per_source: str | None = None
    sources_per_target: str | None = None


@dataclass(frozen=True)
class JoinTemplate:
    """The only equality mapping permitted for a semantic Navigation."""

    navigation_name: str
    source_model: str
    target_model: str
    kind: Literal["direct", "through"]
    source_keys: tuple[str, ...]
    target_keys: tuple[str, ...]
    bridge_name: str | None = None
    bridge_source_columns: tuple[str, ...] = ()
    bridge_target_columns: tuple[str, ...] = ()
    bridge_model: str | None = None
    bridge_source_keys: tuple[str, ...] = ()
    bridge_target_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class SemanticCatalog:
    """Immutable semantic query metadata for exactly one T-Box snapshot."""

    snapshot_hash: str
    models: tuple[SemanticModel, ...]
    navigations: tuple[Navigation, ...]
    join_templates: tuple[JoinTemplate, ...]

    def model(self, name: str) -> SemanticModel:
        for model in self.models:
            if model.name == name:
                return model
        raise OdaError("unknown_concept", f"unknown semantic Model {name!r}")

    def navigation(self, source_model: str, role: str) -> Navigation:
        for navigation in self.navigations:
            if navigation.source_model == source_model and navigation.name == role:
                return navigation
        raise OdaError("unknown_concept", f"unknown semantic Link {source_model}.{role}")

    def join_template(self, source_model: str, role: str) -> JoinTemplate:
        for template in self.join_templates:
            if template.source_model == source_model and template.navigation_name == role:
                return template
        raise OdaError("unknown_concept", f"unknown semantic Link {source_model}.{role}")

    def bridge_template(self, name: str) -> JoinTemplate:
        """Return one generated-only semantic bridge template by its safe name."""
        for template in self.join_templates:
            if template.kind == "through" and template.bridge_model == name:
                return template
        raise OdaError("unknown_concept", f"unknown semantic Link bridge {name!r}")


def _hidden_name(property_name: str) -> str:
    return f"__oda_{property_name}"


def _property_column(name: str, prop: PropertyDef) -> SemanticColumn:
    return SemanticColumn(
        name=name,
        type=prop.type,
        source=prop.source or name,
        description=prop.description,
        enum_values=tuple(value.value for value in prop.values) if prop.values is not None else None,
    )


def _legacy_via_property(
    via: str,
    target_property: PropertyDef,
    *,
    referenced_model: str,
    role: str,
    inverse_role: str | None,
    cardinality: str | None,
) -> SemanticColumn:
    """Make a legacy FK private behind a semantic, collision-safe key name.

    ``via`` is trusted authoring metadata and may name any physical column.  It
    must therefore never influence a Model column name that can be rendered in
    public Modeled SQL guidance.  The role from the FK-owning Model is stable
    across reciprocal 1:N declarations, while distinct semantic roles (for
    example ``customer`` and ``shipping_customer``) receive distinct keys.
    """
    foreign_role = inverse_role if cardinality == "1:N" and inverse_role else role
    semantic_name = referenced_model.lower() if foreign_role == referenced_model.lower() else foreign_role
    return SemanticColumn(
        name=_hidden_name(semantic_name + "_key"),
        type=target_property.type,
        source=via,
        description="Generated internal key for a legacy Link binding.",
        enum_values=tuple(value.value for value in target_property.values)
        if target_property.values is not None
        else None,
    )


def _legacy_scalar_referenced_key(
    object_type: ObjectType,
    object_name: str,
    link_name: str,
) -> tuple[str, PropertyDef]:
    """Return the one declared key a legacy ``via`` may safely reference."""
    if len(object_type.key_parts) != 1:
        raise OdaError(
            "validation_error",
            f"legacy Link {link_name} uses via with composite referenced key {object_name}; use typed pairs",
        )
    key_part = object_type.key_parts[0]
    key_property = object_type.properties.get(key_part)
    if key_property is None:
        raise OdaError(
            "validation_error",
            f"legacy Link {link_name} uses via with implicit key {object_name}.{key_part}; "
            "declare the referenced key Property or migrate to typed pairs",
        )
    return key_part, key_property


def _canonical_hidden(
    hidden: dict[str, dict[str, SemanticColumn]],
    model_name: str,
    column: SemanticColumn,
) -> str:
    existing = hidden[model_name].get(column.name)
    if existing is not None and (existing.type != column.type or existing.source != column.source):
        raise OdaError(
            "validation_error",
            f"conflicting generated key {model_name}.{column.name} in Link bindings",
        )
    hidden[model_name][column.name] = column
    return column.name


def _add_property_hidden(
    hidden: dict[str, dict[str, SemanticColumn]],
    model_name: str,
    property_name: str,
    object_type: ObjectType,
) -> str:
    prop = object_type.properties.get(property_name)
    # v1 permits the implicit ``id`` key without declaring a Property.  It is
    # insufficient for typed Modeled SQL projection, but catalog compilation
    # must still preserve its relationship graph during migration.
    if prop is None:
        return _canonical_hidden(
            hidden,
            model_name,
            SemanticColumn(
                name=_hidden_name(property_name),
                type="unknown",
                source=property_name,
                description="Generated legacy implicit key.",
            ),
        )
    return _canonical_hidden(
        hidden,
        model_name,
        SemanticColumn(
            name=_hidden_name(property_name),
            type=prop.type,
            source=prop.source or property_name,
            description=f"Generated internal key for {property_name}.",
            enum_values=tuple(value.value for value in prop.values) if prop.values is not None else None,
        ),
    )


def _legacy_mapping_signature(link: LinkDef) -> tuple[object, ...]:
    assert link.source is not None
    source = link.source
    if source.condition is not None:
        return ("condition", source.condition)
    if source.via is not None:
        return ("via", source.via)
    if source.pairs is not None:
        return (
            "pairs",
            tuple((pair.source_property, pair.target_property) for pair in source.pairs),
        )
    assert source.join_table is not None
    return (
        "through",
        source.join_table,
        tuple(source.left if isinstance(source.left, list) else [source.left]),
        tuple(source.right if isinstance(source.right, list) else [source.right]),
    )


def _reciprocal_mappings_match(left: LinkDef, right: LinkDef) -> bool:
    left_signature = _legacy_mapping_signature(left)
    right_signature = _legacy_mapping_signature(right)
    if left_signature[0] != right_signature[0]:
        return False
    if left_signature[0] == "via":
        return left_signature == right_signature
    if left_signature[0] == "pairs":
        left_pairs = left_signature[1]
        right_pairs = right_signature[1]
        return left_pairs == tuple((target, source) for source, target in right_pairs)
    if left_signature[0] == "through":
        return (
            left_signature[1] == right_signature[1]
            and left_signature[2] == right_signature[3]
            and left_signature[3] == right_signature[2]
        )
    return left_signature == right_signature


def _navigation(
    *,
    name: str,
    source: str,
    target: str,
    link: LinkDef,
    is_inverse: bool,
    inverse_name: str | None,
) -> Navigation:
    multiplicity = link.multiplicity
    targets_per_source = multiplicity.targets_per_source if multiplicity else None
    sources_per_target = multiplicity.sources_per_target if multiplicity else None
    if is_inverse:
        targets_per_source, sources_per_target = sources_per_target, targets_per_source
    description = link.description
    aliases = tuple(link.aliases)
    if is_inverse and link.inverse is not None and not isinstance(link.inverse, str):
        description = link.inverse.description
        aliases = tuple(link.inverse.aliases)
    return Navigation(
        name=name,
        source_model=source,
        target_model=target,
        description=description,
        aliases=aliases,
        is_inverse=is_inverse,
        inverse_name=inverse_name,
        cardinality=link.cardinality,
        targets_per_source=targets_per_source,
        sources_per_target=sources_per_target,
    )


def compile_semantic_catalog(tbox: TBox, snapshot_hash: str) -> SemanticCatalog:
    """Compile one validated T-Box snapshot into query-only semantic metadata."""
    hidden: dict[str, dict[str, SemanticColumn]] = {name: {} for name in tbox.object_types}
    navigations: list[Navigation] = []
    templates: list[JoinTemplate] = []
    seen_roles: set[tuple[str, str]] = set()

    def add_navigation(navigation: Navigation, template: JoinTemplate) -> None:
        role_key = (navigation.source_model, navigation.name)
        if role_key in seen_roles:
            raise OdaError(
                "validation_error",
                f"duplicate semantic Link role {navigation.source_model}.{navigation.name}",
            )
        seen_roles.add(role_key)
        navigations.append(navigation)
        templates.append(template)

    def direct_template(
        source_name: str,
        role: str,
        target_name: str,
        pairs: tuple[LinkPair, ...],
    ) -> JoinTemplate:
        source_object = tbox.object_types[source_name]
        target_object = tbox.object_types[target_name]
        source_keys = tuple(
            _add_property_hidden(hidden, source_name, pair.source_property, source_object)
            for pair in pairs
        )
        target_keys = tuple(
            _add_property_hidden(hidden, target_name, pair.target_property, target_object)
            for pair in pairs
        )
        return JoinTemplate(role, source_name, target_name, "direct", source_keys, target_keys)

    def through_template(
        source_name: str,
        role: str,
        target_name: str,
        join_table: str,
        source_columns: tuple[str, ...],
        target_columns: tuple[str, ...],
    ) -> JoinTemplate:
        source_object = tbox.object_types[source_name]
        target_object = tbox.object_types[target_name]
        if len(source_columns) != len(source_object.key_parts):
            raise OdaError(
                "validation_error",
                f"Link {source_name}.{role} bridge source columns must match source key arity "
                f"({len(source_object.key_parts)})",
            )
        if len(target_columns) != len(target_object.key_parts):
            raise OdaError(
                "validation_error",
                f"Link {source_name}.{role} bridge target columns must match target key arity "
                f"({len(target_object.key_parts)})",
            )
        source_keys = tuple(
            _add_property_hidden(hidden, source_name, part, source_object)
            for part in source_object.key_parts
        )
        target_keys = tuple(
            _add_property_hidden(hidden, target_name, part, target_object)
            for part in target_object.key_parts
        )
        bridge_model = f"__oda_bridge_{source_name.lower()}_{role}"
        bridge_source_keys = tuple(
            f"__oda_bridge_source_{part}" for part in source_object.key_parts
        )
        bridge_target_keys = tuple(
            f"__oda_bridge_target_{part}" for part in target_object.key_parts
        )
        return JoinTemplate(
            role,
            source_name,
            target_name,
            "through",
            source_keys,
            target_keys,
            bridge_name=join_table,
            bridge_source_columns=source_columns,
            bridge_target_columns=target_columns,
            bridge_model=bridge_model,
            bridge_source_keys=bridge_source_keys,
            bridge_target_keys=bridge_target_keys,
        )

    def legacy_template(source_name: str, role: str, link: LinkDef) -> JoinTemplate:
        assert link.source is not None
        target_name = link.target
        source = link.source
        if source.condition is not None:
            raise OdaError(
                "validation_error",
                f"legacy Link {source_name}.{role} uses a raw condition; use typed pairs, a pure association, or a maintained SQL view",
            )
        if source.pairs is not None:
            return direct_template(source_name, role, target_name, tuple(source.pairs))
        if source.join_table is not None:
            left = tuple(source.left if isinstance(source.left, list) else [source.left])
            right = tuple(source.right if isinstance(source.right, list) else [source.right])
            return through_template(source_name, role, target_name, source.join_table, left, right)

        assert source.via is not None
        if link.cardinality == "M:N":
            raise OdaError(
                "validation_error",
                f"legacy Link {source_name}.{role} uses unsupported M:N via; use a join_table or typed pairs",
            )

        if link.cardinality == "1:N":
            referenced_name = source_name
            referenced_object = tbox.object_types[source_name]
            foreign_model = target_name
        else:
            referenced_name = target_name
            referenced_object = tbox.object_types[target_name]
            foreign_model = source_name
        referenced_part, referenced_property = _legacy_scalar_referenced_key(
            referenced_object,
            referenced_name,
            f"{source_name}.{role}",
        )
        foreign_column = _legacy_via_property(
            source.via,
            referenced_property,
            referenced_model=referenced_name,
            role=role,
            inverse_role=link.inverse if isinstance(link.inverse, str) else None,
            cardinality=link.cardinality,
        )

        if link.cardinality == "1:N":
            foreign_key = _canonical_hidden(hidden, foreign_model, foreign_column)
            owner_key = _add_property_hidden(
                hidden, source_name, referenced_part, referenced_object
            )
            return JoinTemplate(role, source_name, target_name, "direct", (owner_key,), (foreign_key,))

        foreign_key = _canonical_hidden(hidden, source_name, foreign_column)
        target_key = _add_property_hidden(
            hidden, target_name, referenced_part, referenced_object
        )
        return JoinTemplate(role, source_name, target_name, "direct", (foreign_key,), (target_key,))

    if tbox.version == 4:
        for source_name, source_object in tbox.object_types.items():
            for role, link in source_object.links.items():
                assert link.binding is not None
                assert link.inverse is not None and not isinstance(link.inverse, str)
                forward = _navigation(
                    name=role,
                    source=source_name,
                    target=link.target,
                    link=link,
                    is_inverse=False,
                    inverse_name=link.inverse.name,
                )
                inverse = _navigation(
                    name=link.inverse.name,
                    source=link.target,
                    target=source_name,
                    link=link,
                    is_inverse=True,
                    inverse_name=role,
                )
                if link.binding.direct is not None:
                    pairs = tuple(link.binding.direct.pairs)
                    forward_template = direct_template(source_name, role, link.target, pairs)
                    inverse_pairs = tuple(
                        LinkPair(source_property=pair.target_property, target_property=pair.source_property)
                        for pair in pairs
                    )
                    inverse_template = direct_template(link.target, link.inverse.name, source_name, inverse_pairs)
                else:
                    through = link.binding.through
                    assert through is not None
                    forward_template = through_template(
                        source_name,
                        role,
                        link.target,
                        through.join_table,
                        tuple(through.source_columns),
                        tuple(through.target_columns),
                    )
                    inverse_template = through_template(
                        link.target,
                        link.inverse.name,
                        source_name,
                        through.join_table,
                        tuple(through.target_columns),
                        tuple(through.source_columns),
                    )
                add_navigation(forward, forward_template)
                add_navigation(inverse, inverse_template)
    else:
        processed: set[tuple[str, str]] = set()
        for source_name, source_object in tbox.object_types.items():
            for role, link in source_object.links.items():
                link_key = (source_name, role)
                if link_key in processed:
                    continue
                assert link.source is not None
                if link.source.condition is not None:
                    raise OdaError(
                        "validation_error",
                        f"legacy Link {source_name}.{role} uses a raw condition; use typed pairs, a pure association, or a maintained SQL view",
                    )

                if link.inverse is None:
                    add_navigation(
                        _navigation(name=role, source=source_name, target=link.target, link=link, is_inverse=False, inverse_name=None),
                        legacy_template(source_name, role, link),
                    )
                    processed.add(link_key)
                    continue

                assert isinstance(link.inverse, str)
                partner_key = (link.target, link.inverse)
                partner = tbox.object_types[link.target].links[link.inverse]
                if partner.source is not None and partner.source.condition is not None:
                    raise OdaError(
                        "validation_error",
                        f"legacy Link {link.target}.{link.inverse} uses a raw condition; use typed pairs, a pure association, or a maintained SQL view",
                    )
                if not _reciprocal_mappings_match(link, partner):
                    raise OdaError(
                        "validation_error",
                        f"incompatible reciprocal Link mappings for {source_name}.{role} and {link.target}.{link.inverse}",
                    )
                if partner.target != source_name or partner.inverse != role:
                    raise OdaError(
                        "validation_error",
                        f"incompatible reciprocal Link declarations for {source_name}.{role} and {link.target}.{link.inverse}",
                    )
                add_navigation(
                    _navigation(name=role, source=source_name, target=link.target, link=link, is_inverse=False, inverse_name=link.inverse),
                    legacy_template(source_name, role, link),
                )
                add_navigation(
                    _navigation(name=link.inverse, source=link.target, target=source_name, link=partner, is_inverse=True, inverse_name=role),
                    legacy_template(link.target, link.inverse, partner),
                )
                processed.update({link_key, partner_key})

    models = []
    for name, object_type in tbox.object_types.items():
        columns = tuple(
            _property_column(property_name, prop)
            for property_name, prop in object_type.properties.items()
            if prop.visibility == "public"
        )
        key_columns = tuple(
            _add_property_hidden(hidden, name, part, object_type)
            for part in object_type.key_parts
        )
        models.append(
            SemanticModel(
                name=name,
                source=object_type.source,
                key_columns=key_columns,
                title=object_type.title,
                columns=columns,
                hidden=tuple(hidden[name].values()),
            )
        )
    return SemanticCatalog(snapshot_hash, tuple(models), tuple(navigations), tuple(templates))
