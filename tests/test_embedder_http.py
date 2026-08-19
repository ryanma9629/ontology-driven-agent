"""Tests for the OpenAI-compatible HTTP embedder (no real API; mocked)."""

from __future__ import annotations

import json

import httpx
import pytest

from ontoda.errors import OntodaError
from ontoda.recall.http_embedder import OpenAIEmbedder


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_embed_sends_openai_compatible_request() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["body"] = json.loads(request.content)
        captured["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [0.1, 0.2, 0.3]},
                    {"index": 1, "embedding": [0.4, 0.5, 0.6]},
                ],
                "model": "m",
            },
        )

    embedder = OpenAIEmbedder(
        "https://example.com/v1", "sk-test", "qwen-x", dimension=3, client=_client(handler)
    )
    vectors = embedder.embed(["alpha", "beta"])
    assert vectors == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert captured["url"] == "https://example.com/v1/embeddings"
    assert captured["body"]["model"] == "qwen-x"
    assert captured["body"]["input"] == ["alpha", "beta"]
    assert captured["auth"] == "Bearer sk-test"


def test_results_ordered_by_index() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {"index": 1, "embedding": [9.0]},
                    {"index": 0, "embedding": [1.0]},
                ]
            },
        )

    embedder = OpenAIEmbedder(
        "https://example.com/v1", "k", "m", dimension=1, client=_client(handler)
    )
    assert embedder.embed(["a", "b"]) == [[1.0], [9.0]]


def test_dimension_probes_once_when_not_configured() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]})

    embedder = OpenAIEmbedder("https://example.com/v1", "k", "m", client=_client(handler))
    assert embedder.dimension == 2
    assert embedder.dimension == 2
    assert len(calls) == 1  # probed exactly once, cached


def test_configured_dimension_skips_probe() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0]}]})

    embedder = OpenAIEmbedder(
        "https://example.com/v1", "k", "m", dimension=1, client=_client(handler)
    )
    assert embedder.dimension == 1
    assert calls == []


def test_api_error_raises_ontoda_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": "invalid api key"}})

    embedder = OpenAIEmbedder(
        "https://example.com/v1", "bad", "m", dimension=2, client=_client(handler)
    )
    with pytest.raises(OntodaError) as exc:
        embedder.embed(["x"])
    assert exc.value.code == "internal_error"
    assert "401" in exc.value.message
