"""Rebuild the passage index from corpus markdown.

Each chunk is hashed from its text and metadata. A hash that is already stored
is not embedded again. Hashes that disappeared from the corpus are deleted.
Running this against an empty directory does not wipe the index.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from api.rag.chunk import load_corpus
from api.rag.interfaces import Embedder
from api.rag.models import Chunk


class PassageWriter(Protocol):
    def existing_hashes(self) -> set[str]:
        """Hashes currently stored."""

    def upsert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> None:
        """Insert new chunks. An existing hash is left in place."""

    def delete_except(self, keep_hashes: set[str]) -> int:
        """Delete stored hashes that are not in keep_hashes. Return how many were removed."""


@dataclass(frozen=True)
class IngestStats:
    embedded: int
    skipped: int
    deleted: int


def index_chunks(chunks: Sequence[Chunk], store: PassageWriter, embedder: Embedder) -> IngestStats:
    if not chunks:
        raise ValueError("refusing to sync an empty corpus")
    have = store.existing_hashes()
    fresh = [chunk for chunk in chunks if chunk.content_hash not in have]
    vectors = embedder.embed([chunk.text for chunk in fresh]) if fresh else []
    if len(vectors) != len(fresh):
        raise RuntimeError("embedder returned a different number of vectors than chunks")
    store.upsert(fresh, vectors)
    deleted = store.delete_except({chunk.content_hash for chunk in chunks})
    return IngestStats(embedded=len(fresh), skipped=len(chunks) - len(fresh), deleted=deleted)


def ingest_corpus(corpus_dir: Path, store: PassageWriter, embedder: Embedder) -> IngestStats:
    return index_chunks(load_corpus(corpus_dir), store, embedder)
