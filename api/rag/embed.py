"""Embed passage and query text. Vectors are 1536-d unless EMBEDDING_MODEL changes."""

from __future__ import annotations

from typing import Sequence

from api.rag.config import EMBEDDING_DIM, embedding_model, llm_timeout_seconds, openai_api_key


class OpenAIEmbedder:
    def __init__(self, client: object, model: str) -> None:
        self._client = client
        self.model = model

    @classmethod
    def from_env(cls) -> "OpenAIEmbedder":
        from openai import OpenAI

        client = OpenAI(api_key=openai_api_key(), timeout=llm_timeout_seconds())
        return cls(client, embedding_model())

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        batch_size = 64
        for start in range(0, len(texts), batch_size):
            batch = list(texts[start : start + batch_size])
            response = self._client.embeddings.create(model=self.model, input=batch)
            ordered = sorted(response.data, key=lambda item: item.index)
            vectors.extend(item.embedding for item in ordered)
        for vector in vectors:
            if len(vector) != EMBEDDING_DIM:
                raise RuntimeError(
                    f"{self.model} returned {len(vector)} dimensions, expected {EMBEDDING_DIM}"
                )
        return vectors
