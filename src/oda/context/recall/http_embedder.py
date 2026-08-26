"""OpenAI-compatible HTTP embedder (SPEC §11: pluggable embedding provider).

Talks to any ``POST {base_url}/embeddings`` endpoint with a Bearer token,
so it works with OpenAI, Aliyun MaaS, vLLM, Ollama, and friends.

The vector dimension is probed lazily (one request) unless configured, so
the recall index can size its pgvector column correctly.
"""

from __future__ import annotations

from typing import Optional, Sequence

import httpx

from ...errors import OdaError


class OpenAIEmbedder:
    """A Bearer-token, OpenAI-compatible embeddings client."""

    _MAX_BATCH_SIZE = 20

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        dimension: Optional[int] = None,
        client: Optional[httpx.Client] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self._dimension = dimension
        self._dimension_resolved = dimension is not None
        self._client = client or httpx.Client(timeout=30.0)

    @property
    def dimension(self) -> int:
        """The embedding dimension; probes once if not configured."""
        if not self._dimension_resolved:
            self._dimension = len(self.embed(["dimension probe"])[0])
            self._dimension_resolved = True
        assert self._dimension is not None
        return self._dimension

    def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        vectors: list[Sequence[float]] = []
        items = list(texts)
        for start in range(0, len(items), self._MAX_BATCH_SIZE):
            vectors.extend(
                self._embed_batch(items[start : start + self._MAX_BATCH_SIZE])
            )
        return vectors

    def _embed_batch(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        response = self._client.post(
            f"{self.base_url}/embeddings",
            json={"model": self.model, "input": list(texts)},
            headers={"Authorization": f"Bearer {self.api_key}"},
        )
        if response.status_code != 200:
            raise OdaError(
                "internal_error",
                f"embedding API error {response.status_code}: {response.text[:200]}",
                hint="check ODA_EMBEDDING_BASE_URL / ODA_EMBEDDING_API_KEY / "
                "ODA_EMBEDDING_MODEL",
            )
        payload = response.json()
        data = sorted(payload.get("data", []), key=lambda item: item.get("index", 0))
        return [item["embedding"] for item in data]
