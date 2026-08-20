"""Recall layer: hybrid exact+semantic T-Box recall (SPEC §7, §11)."""

from .embed import Embedder, HashEmbedder
from .errors import RecallError
from .factory import DEFAULT_BASE_URL, DEFAULT_MODEL, embedder_from_env
from .http_embedder import OpenAIEmbedder
from .index import (
    ConceptCard,
    RecallIndex,
    RecallResult,
    tbox_hash,
)

__all__ = [
    "ConceptCard",
    "DEFAULT_BASE_URL",
    "DEFAULT_MODEL",
    "Embedder",
    "HashEmbedder",
    "OpenAIEmbedder",
    "RecallError",
    "RecallIndex",
    "RecallResult",
    "embedder_from_env",
    "tbox_hash",
]
