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

from .embed import Embedder, HashEmbedder
from .http_embedder import OpenAIEmbedder

DEFAULT_BASE_URL = (
    "https://llm-iq7g8idyxzuzaqg9.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
)
DEFAULT_MODEL = "qwen3.7-text-embedding"


def embedder_from_env(
    provider: Optional[str] = None,
    model: Optional[str] = None,
    base_url: Optional[str] = None,
    api_key: Optional[str] = None,
) -> Embedder:
    """Build the embedder from explicit args, env vars, or defaults."""
    load_dotenv()
    provider = (provider or os.environ.get("ONTODA_EMBEDDING_PROVIDER", "openai")).lower()
    if provider == "hash":
        return HashEmbedder()
    if provider != "openai":
        raise ValueError(
            f"unknown ONTODA_EMBEDDING_PROVIDER {provider!r}; expected 'openai' or 'hash'"
        )
    resolved = {
        "model": model or os.environ.get("ONTODA_EMBEDDING_MODEL", DEFAULT_MODEL),
        "base_url": base_url or os.environ.get("ONTODA_EMBEDDING_BASE_URL", DEFAULT_BASE_URL),
        "api_key": api_key or os.environ.get("ONTODA_EMBEDDING_API_KEY"),
    }
    if not resolved["api_key"]:
        raise ValueError(
            "ONTODA_EMBEDDING_API_KEY is not set; export it (or add a gitignored .env) "
            "or set ONTODA_EMBEDDING_PROVIDER=hash"
        )
    return OpenAIEmbedder(**resolved)
