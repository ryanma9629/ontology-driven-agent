"""Central configuration for the Oda service.

Precedence (highest wins):

1. Environment variables ``ODA_<SECTION>_<KEY>`` (e.g.
   ``ODA_RECALL_THRESHOLD``, ``ODA_QUERY_MAX_ROWS``)
2. YAML config file (default ``./oda.config.yaml``; override with
   ``--config`` or ``ODA_CONFIG``)
3. Code defaults below

Top-level ``tbox`` / ``dsn`` also accept the legacy ``ODA_TBOX`` /
``ODA_DSN`` environment variables.
"""

from __future__ import annotations

import os
from typing import Literal, Optional, Type

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, TypeAdapter, field_validator

from ..abox.actions.policy import action_validity_periods

_SECTIONS = ("engine", "recall", "query", "relate", "digest", "service", "rate_limit", "agent", "embedding", "chat", "actions")


class ActionsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    principal_id: str | None = Field(default=None, min_length=1, pattern=r"\S")
    grants: dict[str, list[Literal["preview", "execute", "status"]]] = Field(default_factory=dict)
    preauthorized: list[str] = Field(default_factory=list)
    reconcilers: list[str] = Field(default_factory=list)
    validity_periods: dict[str, dict[str, StrictInt]] = Field(default_factory=dict)
    statement_timeout_ms: int = Field(default=5000, ge=1)
    lock_timeout_ms: int = Field(default=1000, ge=1)
    max_affected_rows: int = Field(default=100, ge=1)
    max_output_bytes: int = Field(default=1048576, ge=1)
    max_input_bytes: int = Field(default=65536, ge=1)
    max_http_timeout_seconds: float = Field(default=30.0, gt=0, le=300)
    max_http_response_bytes: int = Field(default=1048576, ge=1)

    @field_validator("validity_periods")
    @classmethod
    def _validity_periods(cls, value: dict[str, dict[str, int]]) -> dict[str, dict[str, int]]:
        action_validity_periods(value)
        return value


class EngineConfig(BaseModel):
    statement_timeout_ms: int = Field(default=5000, ge=1)
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    pool_timeout_seconds: float = Field(default=10.0, gt=0)
    pool_recycle_seconds: int = Field(default=1800, ge=-1)
    pool_pre_ping: bool = True


class RecallConfig(BaseModel):
    threshold: float = 0.4
    token_budget: int = 2000
    top_k: int = 8
    hard_cap: int = 16


class QueryConfig(BaseModel):
    """Budgets for validated read-only Modeled SQL execution."""

    model_config = ConfigDict(extra="forbid")

    max_rows: int = Field(default=100, ge=1)
    max_offset: int = Field(default=10000, ge=0)
    max_response_bytes: int = Field(default=1048576, ge=1)


class RelateConfig(BaseModel):
    max_path_depth: int = 4
    max_paths: int = 20


class DigestConfig(BaseModel):
    max_distinct: int = 50
    max_values: int = 20


class ServiceConfig(BaseModel):
    sample_limit: int = 5
    profile_property_values_limit: int = 50
    feedback_min_downvotes: int = 1
    question_min_failures: int = 2
    error_min_failures: int = 1


class RateLimitConfig(BaseModel):
    """Per-tenant, in-process admission controls for transport tool calls."""

    enabled: bool = True
    requests_per_minute: int = Field(default=120, ge=1)
    burst: int = Field(default=30, ge=1)
    max_concurrent_requests: int = Field(default=16, ge=1)
    max_concurrent_queries: int = Field(default=4, ge=1)
    max_concurrent_actions: int = Field(default=2, ge=1)


class AgentConfig(BaseModel):
    max_turns: int = 8
    max_parallel_tools: int = 4
    max_clarifications: int = 2
    chat_timeout: float = 300.0


class EmbeddingConfig(BaseModel):
    """OpenAI-compatible embedder. No code defaults: model / base_url /
    api_key must be configured (env ODA_EMBEDDING_* or this file)."""

    model: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None


class ChatConfig(BaseModel):
    """Demo chat model. No code defaults: model/base_url/api_key must be configured
    (env ODA_CHAT_* or this file)."""

    model: Optional[str] = None
    base_url: Optional[str] = None
    api_key: Optional[str] = None


class OdaConfig(BaseModel):
    actions: ActionsConfig = Field(default_factory=ActionsConfig)
    tbox: Optional[str] = None
    abox: Optional[str] = None  # A-Box data source DSN (primary name)
    dsn: Optional[str] = None  # deprecated alias for abox
    engine: EngineConfig = Field(default_factory=EngineConfig)
    recall: RecallConfig = Field(default_factory=RecallConfig)
    query: QueryConfig = Field(default_factory=QueryConfig)
    relate: RelateConfig = Field(default_factory=RelateConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    service: ServiceConfig = Field(default_factory=ServiceConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    chat: ChatConfig = Field(default_factory=ChatConfig)

    @property
    def effective_abox(self) -> Optional[str]:
        """A-Box DSN: abox wins, dsn is the deprecated fallback."""
        return self.abox or self.dsn


DEFAULT_CONFIG = OdaConfig()
"""The code-default configuration (used when nothing is configured)."""


def _find_config_file(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    return os.environ.get("ODA_CONFIG") or "oda.config.yaml"


def _coerce(annotation: Type, raw: str):
    return TypeAdapter(annotation).validate_python(raw)


def load_config(path: Optional[str] = None) -> OdaConfig:
    """Build the effective configuration: defaults <- YAML <- env vars."""
    data: dict = {}
    config_path = _find_config_file(path)
    if config_path and os.path.exists(config_path):
        with open(config_path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
        data = {k: v for k, v in raw.items() if k in OdaConfig.model_fields}

    config = OdaConfig.model_validate(data)

    # env overrides: ODA_<SECTION>_<KEY>
    for section in _SECTIONS:
        model = getattr(config, section)
        for key, field in type(model).model_fields.items():
            env_name = f"ODA_{section.upper()}_{key.upper()}"
            value = os.environ.get(env_name)
            if value is not None:
                setattr(model, key, _coerce(field.annotation, value))

    # legacy top-level env names (ODA_ABOX primary, ODA_DSN fallback)
    if config.tbox is None:
        config.tbox = os.environ.get("ODA_TBOX")
    if config.abox is None:
        config.abox = os.environ.get("ODA_ABOX") or os.environ.get("ODA_DSN")
    return config
