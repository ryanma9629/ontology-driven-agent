"""Pydantic models for the Oda T-Box (SPEC §4).

Strict by design: unknown fields are rejected and cross-references are
checked, so a validated TBox can be trusted by later stages (mapping,
recall, query rewriting).
"""

from __future__ import annotations

import re
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

ScalarType = Literal[
    "string",
    "int",
    "float",
    "decimal",
    "boolean",
    "date",
    "datetime",
    "time",
    "uuid",
    "enum",
    "json",
]
Cardinality = Literal["1:1", "1:N", "N:1", "M:N"]

_INVERSE_CARDINALITY: dict[Cardinality, Cardinality] = {
    "1:1": "1:1",
    "1:N": "N:1",
    "N:1": "1:N",
    "M:N": "M:N",
}

_PASCAL_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")
_SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _check_snake(value: str, what: str) -> None:
    if not _SNAKE_RE.match(value):
        raise ValueError(f"{what} {value!r} must be snake_case")


def inverse_cardinality(cardinality: Cardinality) -> Cardinality:
    """Return the cardinality required by a Link's declared inverse."""
    return _INVERSE_CARDINALITY[cardinality]


class ParamDef(BaseModel):
    """An action input or output parameter."""

    model_config = ConfigDict(extra="forbid")

    type: ScalarType
    required: bool = False
    description: Optional[str] = None
    values: Optional[list[str]] = None

    @model_validator(mode="after")
    def _enum_values(self) -> "ParamDef":
        if self.type == "enum" and not self.values:
            raise ValueError("parameter of type 'enum' must declare 'values'")
        if self.values is not None and self.type != "enum":
            raise ValueError("'values' is only valid for parameters of type 'enum'")
        return self


class EnumValueDef(BaseModel):
    """One allowed enum literal and its agent-facing meaning."""

    model_config = ConfigDict(extra="forbid")

    value: str
    description: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)


class PropertyDef(BaseModel):
    """A scalar attribute of an Object Type."""

    model_config = ConfigDict(extra="forbid")

    type: ScalarType
    source: Optional[str] = None
    description: str
    aliases: list[str] = Field(default_factory=list)
    values: Optional[list[EnumValueDef]] = None

    @field_validator("values", mode="before")
    @classmethod
    def _normalize_enum_values(cls, value: object) -> object:
        """Accept v1 literal lists and v2 mappings, storing one canonical form."""
        if isinstance(value, dict):
            normalized: list[dict[str, object]] = []
            for literal, metadata in value.items():
                if not isinstance(metadata, dict):
                    raise ValueError("enum value metadata must be a mapping")
                normalized.append({"value": literal, **metadata})
            return normalized
        if isinstance(value, list):
            return [{"value": item} if isinstance(item, str) else item for item in value]
        return value

    @model_validator(mode="after")
    def _enum_values(self) -> "PropertyDef":
        if self.type == "enum" and not self.values:
            raise ValueError("property of type 'enum' must declare 'values'")
        if self.values is not None and self.type != "enum":
            raise ValueError("'values' is only valid for properties of type 'enum'")
        return self


class KeyDef(BaseModel):
    """An ordered, property-based identity for one Object Type instance."""

    model_config = ConfigDict(extra="forbid")

    parts: list[str] = Field(min_length=1)


class LinkPair(BaseModel):
    """One source-to-target Property equality used to materialize a Link."""

    model_config = ConfigDict(extra="forbid")

    source_property: str
    target_property: str


class LinkSource(BaseModel):
    """The physical binding of a Link (SPEC §5) — exactly one form."""

    model_config = ConfigDict(extra="forbid")

    via: Optional[str] = None  # FK column on the source object's table
    join_table: Optional[str] = None  # M:N join table
    left: Optional[str | list[str]] = None  # join-table column(s) joining to the source side
    right: Optional[str | list[str]] = None  # join-table column(s) joining to the target side
    condition: Optional[str] = None  # explicit join condition (escape hatch)
    pairs: Optional[list[LinkPair]] = None  # Property pairs for a composite direct Link

    @model_validator(mode="after")
    def _exactly_one(self) -> "LinkSource":
        forms = sum(v is not None for v in (self.via, self.join_table, self.condition, self.pairs))
        if forms != 1:
            raise ValueError("link source must be exactly one of: via, join_table, condition, pairs")
        if self.join_table is not None and (self.left is None or self.right is None):
            raise ValueError("join_table source requires 'left' and 'right' columns")
        if self.pairs is not None and not self.pairs:
            raise ValueError("pairs source requires at least one property pair")
        if isinstance(self.left, list) != isinstance(self.right, list):
            raise ValueError("join_table 'left' and 'right' must both be scalars or both be lists")
        if isinstance(self.left, list) and isinstance(self.right, list) and len(self.left) != len(self.right):
            raise ValueError("join_table 'left' and 'right' lists must have equal lengths")
        return self


class LinkDef(BaseModel):
    """A named relationship between two Object Types."""

    model_config = ConfigDict(extra="forbid")

    target: str
    cardinality: Cardinality
    source: LinkSource
    inverse: Optional[str] = None
    description: str
    aliases: list[str] = Field(default_factory=list)


class SqlEffect(BaseModel):
    """Execution backend for a SQL action."""

    model_config = ConfigDict(extra="forbid")

    write: bool = True
    statement: Optional[str] = None
    procedure: Optional[str] = None

    @model_validator(mode="after")
    def _one_of(self) -> "SqlEffect":
        if not self.statement and not self.procedure:
            raise ValueError("sql effect requires 'statement' or 'procedure'")
        return self


class HttpAuth(BaseModel):
    model_config = ConfigDict(extra="forbid")

    header: str
    from_: str = Field("tenant", alias="from")


class HttpEffect(BaseModel):
    """Execution backend for an HTTP action."""

    model_config = ConfigDict(extra="forbid")

    method: str = "POST"
    url: str
    auth: Optional[HttpAuth] = None
    headers: dict[str, str] = Field(default_factory=dict)
    body_template: Optional[str] = None  # $placeholder JSON; default: args as body
    timeout: float = 15.0
    write: bool = True  # write effects go through the approval gate (ADR-0006)


class ActionDef(BaseModel):
    """A named, permissioned operation on an Object Type."""

    model_config = ConfigDict(extra="forbid")

    description: str
    inputs: dict[str, ParamDef] = Field(default_factory=dict)
    outputs: dict[str, ParamDef] = Field(default_factory=dict)
    effect: Literal["sql", "http"]
    idempotent: bool = False
    sql: Optional[SqlEffect] = None
    http: Optional[HttpEffect] = None

    @model_validator(mode="after")
    def _effect_config(self) -> "ActionDef":
        if self.effect == "sql":
            if self.sql is None:
                raise ValueError("effect 'sql' requires a 'sql' config")
            if self.http is not None:
                raise ValueError("effect 'sql' cannot carry an 'http' config")
        else:
            if self.http is None:
                raise ValueError("effect 'http' requires an 'http' config")
            if self.sql is not None:
                raise ValueError("effect 'http' cannot carry a 'sql' config")
        return self

    @model_validator(mode="after")
    def _param_names(self) -> "ActionDef":
        for name in {**self.inputs, **self.outputs}:
            _check_snake(name, "action parameter")
        return self


class ObjectType(BaseModel):
    """A class of things in the domain."""

    model_config = ConfigDict(extra="forbid")

    description: str
    domain: Optional[str] = None
    aliases: list[str] = Field(default_factory=list)
    source: str
    key: Optional[str | KeyDef] = None
    title: Optional[str] = None
    properties: dict[str, PropertyDef] = Field(default_factory=dict)
    links: dict[str, LinkDef] = Field(default_factory=dict)
    actions: dict[str, ActionDef] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _names(self) -> "ObjectType":
        for group, what in (
            (self.properties, "property"),
            (self.links, "link"),
            (self.actions, "action"),
        ):
            for name in group:
                _check_snake(name, what)
        return self

    @property
    def key_parts(self) -> list[str]:
        """Identity Property names, with v1's scalar-key shorthand preserved."""
        if isinstance(self.key, KeyDef):
            return list(self.key.parts)
        return [self.key or "id"]


from .rules import RuleDef


class TBox(BaseModel):
    """The whole T-Box: the ontology's schema layer."""

    model_config = ConfigDict(extra="forbid")

    version: Literal[1, 2, 3] = 1
    domains: dict[str, str] = Field(default_factory=dict)
    object_types: dict[str, ObjectType]
    rules: dict[str, RuleDef] = Field(default_factory=dict)

    _warnings: list[str] = PrivateAttr(default_factory=list)

    @property
    def warnings(self) -> list[str]:
        """Soft-rule findings (missing recommended fields, undeclared domains)."""
        return list(self._warnings)

    @model_validator(mode="after")
    def _check(self) -> "TBox":
        for name in self.object_types:
            if not _PASCAL_RE.match(name):
                raise ValueError(f"object type name {name!r} must be PascalCase")

        for name in self.rules:
            if not _SNAKE_RE.match(name):
                raise ValueError(f"rule name {name!r} must be snake_case")
        if self.version < 3 and self.rules:
            raise ValueError("top-level rules require version 3")
        rule_codes = [rule.code for rule in self.rules.values() if rule.code is not None]
        if len(rule_codes) != len(set(rule_codes)):
            raise ValueError("duplicate rule code")

        for name, ot in self.object_types.items():
            if ot.domain and ot.domain not in self.domains:
                self._warnings.append(
                    f"object_types.{name}: domain {ot.domain!r} is not declared in 'domains'"
                )
            for lname, link in ot.links.items():
                if link.target not in self.object_types:
                    raise ValueError(
                        f"object_types.{name}.links.{lname}: unknown target object type {link.target!r}"
                    )
                target = self.object_types[link.target]
                if link.inverse is not None:
                    if link.inverse not in target.links:
                        raise ValueError(
                            f"object_types.{name}.links.{lname}: inverse {link.inverse!r} "
                            f"is not a link of target {link.target!r}"
                        )
                    inverse_link = target.links[link.inverse]
                    inverse_path = f"object_types.{link.target}.links.{link.inverse}"
                    if inverse_link.target != name:
                        raise ValueError(
                            f"{inverse_path}: inverse link {link.target}.{link.inverse} "
                            f"targets {inverse_link.target!r}, expected {name!r}"
                        )
                    if inverse_link.inverse != lname:
                        raise ValueError(
                            f"{inverse_path}: inverse link {link.target}.{link.inverse} "
                            f"must declare inverse {lname!r}"
                        )
                    expected_cardinality = inverse_cardinality(link.cardinality)
                    if inverse_link.cardinality != expected_cardinality:
                        raise ValueError(
                            f"{inverse_path}: inverse link {link.target}.{link.inverse} "
                            f"has cardinality {inverse_link.cardinality!r}, "
                            f"expected {expected_cardinality!r}"
                        )
                if link.source.pairs is not None:
                    for pair in link.source.pairs:
                        source_prop = ot.properties.get(pair.source_property)
                        target_prop = target.properties.get(pair.target_property)
                        if source_prop is None:
                            raise ValueError(
                                f"object_types.{name}.links.{lname}: source property "
                                f"{pair.source_property!r} is not declared"
                            )
                        if target_prop is None:
                            raise ValueError(
                                f"object_types.{name}.links.{lname}: target property "
                                f"{pair.target_property!r} is not declared on {link.target!r}"
                            )
                        if source_prop.type != target_prop.type:
                            raise ValueError(
                                f"object_types.{name}.links.{lname}: property pair "
                                f"{pair.source_property!r}/{pair.target_property!r} has incompatible types"
                            )

            if self.version < 2:
                continue
            if not isinstance(ot.key, KeyDef):
                raise ValueError(
                    f"object_types.{name}: version 2 requires key.parts referencing Properties"
                )
            for part in ot.key.parts:
                if part not in ot.properties:
                    raise ValueError(
                        f"object_types.{name}: key part {part!r} is not a declared property"
                    )
            if ot.title is None:
                raise ValueError(f"object_types.{name}: version 2 requires a title property")
            if ot.title not in ot.properties:
                raise ValueError(
                    f"object_types.{name}: title {ot.title!r} is not a declared property"
                )
            for pname, prop in ot.properties.items():
                if prop.type == "enum":
                    assert prop.values is not None  # guaranteed by PropertyDef
                    for value in prop.values:
                        if value.description is None:
                            raise ValueError(
                                f"object_types.{name}.properties.{pname}: version 2 enum value "
                                f"{value.value!r} requires a description"
                            )
        return self
