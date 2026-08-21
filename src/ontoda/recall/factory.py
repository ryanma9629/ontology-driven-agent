"""Embedder selection from environment/config (SPEC §11).

The embedder is an OpenAI-compatible HTTP embedder; ``model`` /
``base_url`` / ``api_key`` are required (no code defaults) and resolved
from explicit args, env vars, or the config file. Nothing is ever read
from code.
"""

from __future__ import annotations

import os
from typing import Optional

from dotenv import load_dotenv

from ..config import DEFAULT_CONFIG, OntodaConfig
from .embed import Embedder
from .http_embedder import OpenAIEmbedder


def embedder_from_env(
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
    config: Optional[OntodaConfig] = None,
) -> Embedder:
    """Build the OpenAI-compatible embedder; all three fields are required."""
    load_dotenv()
    config = config or DEFAULT_CONFIG
    ec = config.embedding

    resolved_model = model or os.environ.get("ONTODA_EMBEDDING_MODEL") or ec.model
    resolved_url = base_url or os.environ.get("ONTODA_EMBEDDING_BASE_URL") or ec.base_url
    resolved_key = api_key or os.environ.get("ONTODA_EMBEDDING_API_KEY") or ec.api_key

    missing = []
    if not resolved_model:
        missing.append("ONTODA_EMBEDDING_MODEL (or config embedding.model)")
    if not resolved_url:
        missing.append("ONTODA_EMBEDDING_BASE_URL (or config embedding.base_url)")
    if not resolved_key:
        missing.append("ONTODA_EMBEDDING_API_KEY (or config embedding.api_key)")
    if missing:
        raise ValueError("embedding configuration missing: " + ", ".join(missing))

    return OpenAIEmbedder(
        model=resolved_model, base_url=resolved_url, api_key=resolved_key
    )
