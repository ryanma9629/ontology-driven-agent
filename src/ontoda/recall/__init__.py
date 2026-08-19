"""Recall layer: hybrid exact+semantic T-Box recall (SPEC §7, §11)."""

from .embed import Embedder, HashEmbedder
from .errors import RecallError
from .factory import DEFAULT_BASE_URL, DEFAULT_MODEL, embedder_from_env
from .http_embedder import OpenAIEmbedder
from .index import (
    DEFAULT_THRESHOLD,
    DEFAULT_TOKEN_BUDGET,
    DEFAULT_TOP_K,
    HARD_CAP,
    ConceptCard,
    RecallIndex,
    RecallResult,
    tbox_hash,
)

__all__ = [
    "ConceptCard",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "DEFAULT_THRESHOLD",
    "DEFAULT_TOKEN_BUDGET",
    "DEFAULT_TOP_K",
    "Embedder",
    "HARD_CAP",
    "HashEmbedder",
    "OpenAIEmbedder",
    "RecallError",
    "RecallIndex",
    "RecallResult",
    "embedder_from_env",
    "tbox_hash",
]
