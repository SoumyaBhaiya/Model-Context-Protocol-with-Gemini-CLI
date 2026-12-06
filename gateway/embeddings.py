"""Embedding provider abstraction for ingestion and hybrid search."""

from __future__ import annotations

import logging
from functools import lru_cache
from typing import Iterable

from gateway.config import get_settings

logger = logging.getLogger(__name__)


class EmbeddingClient:
    """Thin wrapper supporting local fastembed, Gemini API, or disabled embeddings."""

    def __init__(self, provider: str, model: str, dim: int, gemini_api_key: str = "") -> None:
        self.provider = provider.strip().lower()
        self.model = model
        self.dim = dim
        self.gemini_api_key = gemini_api_key
        self._fastembed_model = None
        self._genai_client = None

    @property
    def enabled(self) -> bool:
        return self.provider in {"fastembed", "gemini"}

    def _ensure_backend(self) -> None:
        if self.provider == "fastembed" and self._fastembed_model is None:
            from fastembed import TextEmbedding

            self._fastembed_model = TextEmbedding(model_name=self.model)
        elif self.provider == "gemini" and self._genai_client is None:
            if not self.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is required when EMBEDDING_PROVIDER=gemini")
            from google import genai

            self._genai_client = genai.Client(api_key=self.gemini_api_key)

    def embed_texts(self, texts: Iterable[str], batch_size: int = 128) -> list[list[float]]:
        """Return float vectors for an iterable of texts."""
        items = [t if t.strip() else "empty" for t in texts]
        if not items:
            return []
        if not self.enabled:
            raise RuntimeError("Embeddings are disabled (EMBEDDING_PROVIDER=none)")

        self._ensure_backend()

        if self.provider == "fastembed":
            vectors: list[list[float]] = []
            for vec in self._fastembed_model.embed(items, batch_size=batch_size):
                vectors.append([float(x) for x in vec])
            return vectors

        if self.provider == "gemini":
            from google.genai import types

            vectors = []
            for start in range(0, len(items), batch_size):
                chunk = items[start : start + batch_size]
                resp = self._genai_client.models.embed_content(
                    model=self.model,
                    contents=chunk,
                    config=types.EmbedContentConfig(output_dimensionality=self.dim),
                )
                for emb in resp.embeddings:
                    vectors.append([float(x) for x in emb.values])
            return vectors

        raise ValueError(f"Unsupported embedding provider: {self.provider}")

    def embed_query(self, text: str) -> list[float] | None:
        """Embed a single query string, returning None if embeddings are disabled."""
        if not self.enabled:
            return None
        try:
            return self.embed_texts([text])[0]
        except Exception as exc:
            logger.warning("Query embedding failed, falling back to keyword-only search: %s", exc)
            return None


@lru_cache(maxsize=1)
def get_embedding_client() -> EmbeddingClient:
    """Return cached embedding client built from GatewaySettings."""
    settings = get_settings()
    return EmbeddingClient(
        provider=settings.embedding_provider,
        model=settings.embedding_model,
        dim=settings.embedding_dim,
        gemini_api_key=settings.gemini_api_key,
    )
