"""Unit tests for the deterministic HashEmbedder (no database needed)."""

from __future__ import annotations

from oda.context.recall import HashEmbedder


def _dot(u, v) -> float:
    return sum(x * y for x, y in zip(u, v))


def test_dimension_is_configurable() -> None:
    assert HashEmbedder(dimension=48).dimension == 48
    assert len(HashEmbedder(dimension=48).embed(["x"])[0]) == 48


def test_deterministic_across_calls() -> None:
    embedder = HashEmbedder()
    assert embedder.embed(["invoice billing"])[0] == embedder.embed(["invoice billing"])[0]


def test_vectors_are_l2_normalized() -> None:
    v = HashEmbedder(dimension=128).embed(["customer support employee"])[0]
    assert abs(sum(x * x for x in v) - 1.0) < 1e-9


def test_empty_text_embeds_to_zero_vector() -> None:
    v = HashEmbedder().embed([""])[0]
    assert all(x == 0.0 for x in v)


def test_similar_texts_score_higher_than_unrelated() -> None:
    embedder = HashEmbedder(dimension=256)
    a = embedder.embed(["invoice billing total"])[0]
    b = embedder.embed(["invoice billing address"])[0]
    c = embedder.embed(["heavy metal album"])[0]
    assert _dot(a, b) > _dot(a, c)
