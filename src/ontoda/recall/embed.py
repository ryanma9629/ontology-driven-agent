"""Embedding providers for T-Box recall (SPEC §11 hybrid recall).

The production embedder is pluggable (any provider exposing an
``embed(texts) -> vectors`` protocol); ``HashEmbedder`` is a
deterministic, dependency-free implementation used by tests and local
development — its vectors are not high quality, but the recall pipeline
(embedding, pgvector storage, similarity, merging) is exercised for real.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

_WORD_RE = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    """A text embedder producing L2-normalized vectors of fixed dimension."""

    dimension: int

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


class HashEmbedder:
    """Deterministic bag-of-tokens embedder for tests and local development.

    Character n-grams plus words are hashed with blake2b into a
    fixed-dimension bag; the vector is L2-normalized. Identical text
    always produces an identical vector (stable across processes).
    """

    def __init__(self, dimension: Optional[int] = None, n_gram: Optional[int] = None) -> None:
        from ..config import DEFAULT_CONFIG

        rc = DEFAULT_CONFIG.recall
        if dimension is None:
            dimension = rc.hash_dimension
        if n_gram is None:
            n_gram = rc.hash_n_gram
        if dimension <= 0:
            raise ValueError("dimension must be positive")
        if n_gram <= 0:
            raise ValueError("n_gram must be positive")
        self.dimension = dimension
        self.n_gram = n_gram

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        return [self._embed_one(text) for text in texts]

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dimension
        lowered = text.lower()
        for token in self._tokens(lowered):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest, "big") % self.dimension
            vec[idx] += 1.0
        norm = math.sqrt(sum(v * v for v in vec))
        if norm == 0.0:
            return vec
        return [v / norm for v in vec]

    def _tokens(self, text: str):
        yield from (text[i : i + self.n_gram] for i in range(len(text) - self.n_gram + 1))
        yield from _WORD_RE.findall(text)
