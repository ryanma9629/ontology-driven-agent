"""Embedder selection from environment/config (SPEC §11).

Defaults to an OpenAI-compatible HTTP embedder; set
``ONTODA_EMBEDDING_PROVIDER=hash`` for the deterministic local embedder.
The API key is read only from the environment (or a gitignored ``.env``),
never from code.
"""

from __future__ import annotations

import os
from typing import Optional

from dotenv import load_dotenv

from ..config import DEFAULT_CONFIG, OntodaConfig
from .embed import Embedder, HashEmbedder
from .http_embedder import OpenAIEmbedder


def embedder_from_env(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    config: Optional[OntodaConfig] = None,
) -> Embedder:
    """Build the embedder from explicit args, env vars, or config.

    There are no code defaults for the vendor endpoint or model name: an
    OpenAI-compatible embedder requires ``model`` + ``base_url`` from the
    environment (``ONTODA_EMBEDDING_MODEL`` / ``ONTODA_EMBEDDING_BASE_URL``)
    or the config file, and an API key from the environment.
    """
    load_dotenv()
    config = config or DEFAULT_CONFIG
    ec = config.embedding
    provider = (
        provider
        or os.environ.get("ONTODA_EMBEDDING_PROVIDER")
        or ec.provider
        or "openai"
    ).lower()
    if provider == "hash":
        return HashEmbedder()
    if provider != "openai":
        raise ValueError(
            f"unknown ONTODA_EMBEDDING_PROVIDER {provider!r}; expected 'openai' or 'hash'"
        )
    resolved_model = model or os.environ.get("ONTODA_EMBEDDING_MODEL") or ec.model
    resolved_url = base_url or os.environ.get("ONTODA_EMBEDDING_BASE_URL") or ec.base_url
    resolved_key = api_key or os.environ.get("ONTODA_EMBEDDING_API_KEY")

    missing = []
    if not resolved_model:
        missing.append("ONTODA_EMBEDDING_MODEL (or config embedding.model)")
    if not resolved_url:
        missing.append("ONTODA_EMBEDDING_BASE_URL (or config embedding.base_url)")
    if not resolved_key:
        missing.append("ONTODA_EMBEDDING_API_KEY")
    if missing:
        raise ValueError(
            "embedding configuration missing: "
            + ", ".join(missing)
            + "; or set ONTODA_EMBEDDING_PROVIDER=hash"
        )
    return OpenAIEmbedder(
        model=resolved_model, base_url=resolved_url, api_key=resolved_key
    )
