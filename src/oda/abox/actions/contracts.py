"""Typed, transport-neutral contracts for durable Action invocations.

These runtime records are derived from a T-Box Action definition.  They are
not a second Action authoring language.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, model_validator

from ...tbox.model import ActionDef, ObjectType

ActionMode = Literal["preview", "execute", "status"]
InvocationStatus = Literal[
    "prepared",
    "pending_approval",
    "ready",
    "running",
    "succeeded",
    "failed",
    "unknown",
    "denied",
    "expired",
]
EffectState = Literal["not_started", "not_applied", "applied", "unknown"]


_BUSINESS_FIELDS = ("concept", "action", "key", "args", "idempotency_key", "expected_schema_ver")


def _request_schema(schema: dict) -> None:
    """Publish the same presence-based forms enforced by the runtime validator."""
    schema["oneOf"] = [
        {
            "properties": {"mode": {"enum": ["preview", "execute"]},
                           "concept": {"type": "string", "minLength": 1},
                           "action": {"type": "string", "minLength": 1}},
            "required": ["concept", "action"], "not": {"required": ["invocation_id"]},
        },
        {
            "properties": {"mode": {"enum": ["execute", "status"]},
                           "invocation_id": {"type": "string", "format": "uuid"}},
            "required": ["invocation_id"],
            "not": {"anyOf": [{"required": [name]} for name in _BUSINESS_FIELDS]},
        },
    ]


class InvokeActionRequest(BaseModel):
    """One of a new preview/execute request or an invocation-status request."""

    model_config = ConfigDict(extra="forbid", json_schema_extra=_request_schema)

    mode: ActionMode
    concept: str | None = None
    action: str | None = None
    key: Any = None
    args: dict[str, Any] | None = None
    idempotency_key: str | None = None
    expected_schema_ver: str | None = None
    invocation_id: UUID | None = None

    @model_validator(mode="after")
    def _validate_shape(self) -> "InvokeActionRequest":
        has_explicit_business_fields = bool(self.model_fields_set.intersection(_BUSINESS_FIELDS))
        if self.mode == "status":
            if self.invocation_id is None:
                raise ValueError("status requires invocation_id")
            if has_explicit_business_fields:
                raise ValueError("status accepts only invocation_id")
            return self
        if self.mode == "preview":
            if "invocation_id" in self.model_fields_set:
                raise ValueError("preview does not accept invocation_id")
            if not self.concept or not self.action:
                raise ValueError("preview requires concept and action")
            return self

        if self.invocation_id is not None:
            if has_explicit_business_fields:
                raise ValueError("execute accepts either invocation_id or a new action reference, not both")
            return self
        if "invocation_id" in self.model_fields_set:
            raise ValueError("execute accepts either invocation_id or a new action reference, not both")
        if not self.concept or not self.action:
            raise ValueError("execute requires either invocation_id or concept and action")
        return self


class ActionToolResult(BaseModel):
    """A standard Action-tool envelope independent of transport success."""

    model_config = ConfigDict(extra="forbid")

    ok: bool
    data: ActionResult | None = None
    error: dict[str, Any] | None = None


@dataclass(frozen=True)
class ActionActor:
    """Identity established by a trusted transport, never Agent arguments."""

    tenant_id: str
    principal_id: str
    calling_principal_id: str | None = None
    authorized_action: str | None = None
    authorized_mode: ActionMode | None = None
    authorized_review_action: str | None = None


@dataclass(frozen=True)
class ResolvedAction:
    concept: str
    action_name: str
    object_type: ObjectType
    action: ActionDef
    schema_ver: str
    execution_ver: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]

    @property
    def action_id(self) -> str:
        return f"{self.concept}.{self.action_name}"


@dataclass(frozen=True)
class ActionIntent:
    actor: ActionActor
    resolved: ResolvedAction
    target_key: dict[str, Any] | None
    args: dict[str, Any]
    bound_parameters: dict[str, Any]
    idempotency_key: str | None
    expected_schema_ver: str | None


@dataclass(frozen=True)
class ActionPreview:
    available: bool
    changes: list[dict[str, Any]] = field(default_factory=list)
    limitation: str | None = None


@dataclass(frozen=True)
class ActionInspection:
    allowed: bool
    state: dict[str, Any] = field(default_factory=dict)
    preview: ActionPreview = field(default_factory=lambda: ActionPreview(available=False))
    reason_code: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class InvocationRecord:
    invocation_id: UUID
    actor: ActionActor
    concept: str
    action_name: str
    schema_ver: str
    execution_ver: str
    target_key: dict[str, Any] | None
    args: dict[str, Any]
    request_fingerprint: str
    idempotency_key: str | None
    status: InvocationStatus
    effect_state: EffectState
    created_at: datetime
    updated_at: datetime
    attempt_token: UUID | None = None
    validation_contract: dict[str, Any] | None = None
    inspection: dict[str, Any] | None = None
    inspection_fingerprint: str | None = None
    inspected_at: datetime | None = None
    expires_at: datetime | None = None
    execution_expires_at: datetime | None = None
    approval_fingerprint: str | None = None
    reviewed_by: str | None = None
    reviewed_at: datetime | None = None
    provider_kind: str | None = None
    lease_expires_at: datetime | None = None
    receipt: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class ActionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: ActionMode
    invocation_id: UUID
    status: InvocationStatus
    effect_state: EffectState
    action: str
    target: dict[str, Any] | None
    schema_ver: str
    execution_ver: str
    created_at: datetime
    observed_at: datetime | None
    updated_at: datetime
    expires_at: datetime | None
    approval: dict[str, Any]
    preview: dict[str, Any]
    result: dict[str, Any] | None = None
    result_available: bool = False
    error: dict[str, Any] | None = None
    next_step: str | None = None


ActionToolResult.model_rebuild()
