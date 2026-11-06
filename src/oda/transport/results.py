"""Public query DTOs; column semantics come from the compiler, not another schema."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, RootModel


class QueryColumn(BaseModel):
    name: str
    type: str


class QueryValidationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["validate"]
    valid: Literal[True]
    validation_scope: Literal["static"]
    schema_ver: str
    columns: list[QueryColumn]
    effective_limit: int = Field(ge=0)
    preflight_id: str


class QueryMetadata(BaseModel):
    schema_ver: str
    columns: list[QueryColumn]
    effective_limit: int = Field(ge=0)
    truncation_reasons: list[str]
    reference_level: Literal["none", "query", "row"]


class QueryExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[dict[str, Any]]
    truncated: bool
    metadata: QueryMetadata
    digest: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    ref: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)


class QuerySuccess(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: Literal[True]
    data: QueryValidationResult | QueryExecutionResult


class RepairRequirements(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    repair_class: str = Field(alias="class")
    max_equivalent_retries: int = Field(ge=0)
    next_step: str


class ToolError(BaseModel):
    code: str
    message: str
    hint: str | None = Field(default=None, exclude_if=lambda value: value is None)
    details: dict[str, Any] | None = Field(default=None, exclude_if=lambda value: value is None)
    repair: RepairRequirements | None = Field(default=None, exclude_if=lambda value: value is None)


class ToolFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: Literal[False]
    error: ToolError


class QueryToolResult(RootModel[QuerySuccess | ToolFailure]):
    # Both union members are objects; MCP requires this at the schema root.
    model_config = ConfigDict(json_schema_extra={"type": "object"})
