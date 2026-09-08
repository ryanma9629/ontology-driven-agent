"""Recall layer: hybrid exact+semantic T-Box recall (SPEC §7, §11)."""

from .embed import Embedder, HashEmbedder
from .errors import RecallError
from .factory import embedder_from_env
from .http_embedder import OpenAIEmbedder
from .index import (
    ConceptCard,
    RecallIndex,
    RecallResult,
    tbox_hash,
)
from .operations import RecallOperations

__all__ = [
    "ConceptCard",
    "Embedder",
    "HashEmbedder",
    "OpenAIEmbedder",
    "RecallError",
    "RecallIndex",
    "RecallOperations",
    "RecallResult",
    "embedder_from_env",
    "tbox_hash",
]
