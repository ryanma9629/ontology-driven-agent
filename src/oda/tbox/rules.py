"""Pydantic schema models for first-class T-Box Rules."""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from .model import ScalarType, _check_snake

RuleKind = Literal["object_type", "rule"]
RuleSetOperator = Literal["all_of", "any_of", "exclude"]

_SCALAR_ADAPTERS: dict[str, TypeAdapter[Any]] = {
    "string": TypeAdapter(str),
    "int": TypeAdapter(int),
    "float": TypeAdapter(float),
    "decimal": TypeAdapter(Decimal),
    "boolean": TypeAdapter(bool),
    "date": TypeAdapter(date),
    "datetime": TypeAdapter(datetime),
    "time": TypeAdapter(time),
    "uuid": TypeAdapter(UUID),
    "enum": TypeAdapter(str),
    "json": TypeAdapter(Any),
}


class RuleConstantDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ScalarType
    value: Any
    description: str
    values: list[str] | None = None

    @model_validator(mode="after")
    def _validate_value(self) -> "RuleConstantDef":
        if self.type == "enum" and not self.values:
            raise ValueError("constant of type 'enum' must declare 'values'")
        if self.values is not None and self.type != "enum":
            raise ValueError("'values' is only valid for constants of type 'enum'")
        parsed = _SCALAR_ADAPTERS[self.type].validate_python(self.value)
        self.value = _SCALAR_ADAPTERS[self.type].dump_python(parsed, mode="json")
        if self.type == "enum" and self.value not in self.values:
            raise ValueError("constant enum value must be one of its declared allowed values")
        return self


class RuleInputDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: ScalarType
    required: bool = True
    description: str
    values: list[str] | None = None

    @model_validator(mode="after")
    def _enum_values(self) -> "RuleInputDef":
        if self.type == "enum" and not self.values:
            raise ValueError("input of type 'enum' must declare 'values'")
        if self.values is not None and self.type != "enum":
            raise ValueError("'values' is only valid for inputs of type 'enum'")
        return self


class RuleUsesDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    object_types: list[str] = Field(default_factory=list)
    rules: list[str] = Field(default_factory=list)


class RuleOutcomeDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    description: str

    @model_validator(mode="after")
    def _name(self) -> "RuleOutcomeDef":
        _check_snake(self.name, "rule outcome")
        return self


class RuleWorkflowScopeBinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    step: str
    subject_key: str
    to_filter: str


class RuleResultDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_key: dict[str, str]
    scope_bindings: dict[str, str] | list[RuleWorkflowScopeBinding]


class RuleCombineDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    operator: RuleSetOperator
    inputs: list[str] = Field(min_length=2)


class RuleWorkflowStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    query: dict[str, Any] | None = None
    rule: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    combine: RuleCombineDef | None = None

    @model_validator(mode="after")
    def _exactly_one_kind(self) -> "RuleWorkflowStep":
        forms = sum(value is not None for value in (self.query, self.rule, self.combine))
        if forms != 1:
            raise ValueError("workflow step must contain exactly one of: query, rule, combine")
        if self.inputs and self.rule is None:
            raise ValueError("workflow step inputs are only valid on a rule step")
        return self


class RuleWorkflowDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    steps: list[RuleWorkflowStep] = Field(min_length=1)
    result_step: str
    assessed_step: str | None = None

    @model_validator(mode="after")
    def _unique_step_ids(self) -> "RuleWorkflowDef":
        ids = [step.id for step in self.steps]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate workflow step id")
        return self


class RuleImplementationDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: dict[str, Any] | None = None
    workflow: RuleWorkflowDef | None = None
    result: RuleResultDef

    @model_validator(mode="after")
    def _exactly_one_execution_form(self) -> "RuleImplementationDef":
        if (self.query is None) == (self.workflow is None):
            raise ValueError("rule implementation must contain exactly one of: query, workflow")
        return self


class RuleDef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str | None = None
    display_name: str
    description: str
    aliases: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    subject: str
    statement: str
    uses: RuleUsesDef = Field(default_factory=RuleUsesDef)
    constants: dict[str, RuleConstantDef] = Field(default_factory=dict)
    inputs: dict[str, RuleInputDef] = Field(default_factory=dict)
    outcome: RuleOutcomeDef
    implementation: RuleImplementationDef | None = None

    @model_validator(mode="after")
    def _names(self) -> "RuleDef":
        for name in self.constants:
            _check_snake(name, "rule constant")
        for name in self.inputs:
            _check_snake(name, "rule input")
        return self
