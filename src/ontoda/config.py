"""Central configuration for the Ontoda service.

Precedence (highest wins):

1. Environment variables ``ONTODA_<SECTION>_<KEY>`` (e.g.
   ``ONTODA_RECALL_THRESHOLD``, ``ONTODA_QUERY_MAX_DEPTH``)
2. YAML config file (default ``./ontoda.yaml``; override with
   ``--config`` or ``ONTODA_CONFIG``)
3. Code defaults below

Top-level ``tbox`` / ``dsn`` also accept the legacy ``ONTODA_TBOX`` /
``ONTODA_DSN`` environment variables.
"""

from __future__ import annotations

import os
from typing import Optional, Type

import yaml
from pydantic import BaseModel, Field, TypeAdapter

_SECTIONS = ("engine", "recall", "query", "relate", "digest", "service", "agent", "tui", "embedding", "chat")


class EngineConfig(BaseModel):
    statement_timeout_ms: int = 5000


class RecallConfig(BaseModel):
    threshold: float = 0.4
    token_budget: int = 2000
    top_k: int = 8
    hard_cap: int = 16
    hash_dimension: int = 128  # deterministic HashEmbedder fallback
    hash_n_gram: int = 3


class QueryConfig(BaseModel):
    max_depth: int = 4
    max_rows: int = 100


class RelateConfig(BaseModel):
    max_path_depth: int = 4
    max_paths: int = 20


class DigestConfig(BaseModel):
    max_distinct: int = 50
    max_values: int = 20


class ServiceConfig(BaseModel):
    sample_limit: int = 5
    property_values_limit: int = 50
    feedback_min_downvotes: int = 1
    question_min_failures: int = 2
    error_min_failures: int = 1


class AgentConfig(BaseModel):
    max_turns: int = 8
    max_parallel_tools: int = 4
    max_clarifications: int = 2
    chat_timeout: float = 300.0


class TuiConfig(BaseModel):
    trace_max_lines: int = 2000


class EmbeddingConfig(BaseModel):
    """OpenAI-compatible embedder. No code defaults: model/base_url must be
    configured (env ONTODA_EMBEDDING_* or this file), or use provider=hash."""

    provider: str = "openai"
    model: Optional[str] = None
    base_url: Optional[str] = None


class ChatConfig(BaseModel):
    """Demo chat model. No code defaults: model/base_url must be configured
    (env ONTODA_CHAT_* or this file)."""

    model: Optional[str] = None
    base_url: Optional[str] = None


class OntodaConfig(BaseModel):
    tbox: Optional[str] = None
    abox: Optional[str] = None  # A-Box data source DSN (primary name)
    dsn: Optional[str] = None  # deprecated alias for abox
    engine: EngineConfig = Field(default_factory=EngineConfig)
    recall: RecallConfig = Field(default_factory=RecallConfig)
    query: QueryConfig = Field(default_factory=QueryConfig)
    relate: RelateConfig = Field(default_factory=RelateConfig)
    digest: DigestConfig = Field(default_factory=DigestConfig)
    service: ServiceConfig = Field(default_factory=ServiceConfig)
    agent: AgentConfig = Field(default_factory=AgentConfig)
    tui: TuiConfig = Field(default_factory=TuiConfig)
    embedding: EmbeddingConfig = Field(default_factory=EmbeddingConfig)
    chat: ChatConfig = Field(default_factory=ChatConfig)

    @property
    def effective_abox(self) -> Optional[str]:
        """A-Box DSN: abox wins, dsn is the deprecated fallback."""
        return self.abox or self.dsn


DEFAULT_CONFIG = OntodaConfig()
"""The code-default configuration (used when nothing is configured)."""


def _find_config_file(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    return os.environ.get("ONTODA_CONFIG") or "ontoda.config.yaml"


def _coerce(annotation: Type, raw: str):
    return TypeAdapter(annotation).validate_python(raw)


def load_config(path: Optional[str] = None) -> OntodaConfig:
    """Build the effective configuration: defaults <- YAML <- env vars."""
    data: dict = {}
    config_path = _find_config_file(path)
    if config_path and os.path.exists(config_path):
        with open(config_path, encoding="utf-8") as handle:
            raw = yaml.safe_load(handle) or {}
        data = {k: v for k, v in raw.items() if k in OntodaConfig.model_fields}

    config = OntodaConfig.model_validate(data)

    # env overrides: ONTODA_<SECTION>_<KEY>
    for section in _SECTIONS:
        model = getattr(config, section)
        for key, field in type(model).model_fields.items():
            env_name = f"ONTODA_{section.upper()}_{key.upper()}"
            value = os.environ.get(env_name)
            if value is not None:
                setattr(model, key, _coerce(field.annotation, value))

    # legacy top-level env names (ONTODA_ABOX primary, ONTODA_DSN fallback)
    if config.tbox is None:
        config.tbox = os.environ.get("ONTODA_TBOX")
    if config.abox is None:
        config.abox = os.environ.get("ONTODA_ABOX") or os.environ.get("ONTODA_DSN")
    return config
