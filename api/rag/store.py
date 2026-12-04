"""Postgres passage index. Cosine distance comes from pgvector; scores are similarity."""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from api.rag.config import EMBEDDING_DIM, database_url
from api.rag.models import Chunk, ScoredPassage

_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class PgVectorStore:
    def __init__(self, url: str) -> None:
        self.url = url

    @classmethod
    def from_env(cls) -> "PgVectorStore":
        return cls(database_url())

    def connect(self):
        import psycopg
        from pgvector.psycopg import register_vector

        conn = psycopg.connect(self.url, connect_timeout=5)
        register_vector(conn)
        return conn

    def ensure_schema(self) -> None:
        import psycopg

        statements = [part.strip() for part in _SCHEMA_PATH.read_text(encoding="utf-8").split(";") if part.strip()]
        with psycopg.connect(self.url, connect_timeout=5) as conn:
            for statement in statements:
                conn.execute(statement)
            conn.commit()

    def existing_hashes(self) -> set[str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT content_hash FROM passages").fetchall()
        return {row[0] for row in rows}

    def upsert(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]]) -> None:
        if len(chunks) != len(vectors):
            raise ValueError("each chunk needs one embedding")
        if not chunks:
            return
        for vector in vectors:
            if len(vector) != EMBEDDING_DIM:
                raise ValueError(f"expected {EMBEDDING_DIM} dimensions, got {len(vector)}")
        sql = """
            INSERT INTO passages (
                id, content_hash, source_path, title, heading, tier, area, source_url, text, embedding
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (content_hash) DO UPDATE SET
                source_path = EXCLUDED.source_path,
                title = EXCLUDED.title,
                heading = EXCLUDED.heading,
                tier = EXCLUDED.tier,
                area = EXCLUDED.area,
                source_url = EXCLUDED.source_url,
                text = EXCLUDED.text
        """
        rows = [
            (
                chunk.content_hash,
                chunk.content_hash,
                chunk.source_path,
                chunk.title,
                chunk.heading,
                list(chunk.tier),
                chunk.area,
                chunk.source_url,
                chunk.text,
                list(vector),
            )
            for chunk, vector in zip(chunks, vectors)
        ]
        with self.connect() as conn:
            with conn.cursor() as cur:
                cur.executemany(sql, rows)
            conn.commit()

    def delete_except(self, keep_hashes: set[str]) -> int:
        """Drop passages that are no longer in the corpus. A full ingest passes every current hash."""
        with self.connect() as conn:
            if keep_hashes:
                cur = conn.execute(
                    "DELETE FROM passages WHERE NOT (content_hash = ANY(%s::text[])) RETURNING id",
                    (list(keep_hashes),),
                )
            else:
                cur = conn.execute("DELETE FROM passages RETURNING id")
            deleted = cur.fetchall()
            conn.commit()
        return len(deleted)

    def search(
        self,
        embedding: Sequence[float],
        tiers: Sequence[str],
        top_k: int,
    ) -> list[ScoredPassage]:
        if not tiers:
            return []
        # <=> is cosine distance. Similarity is 1 minus that distance.
        sql = """
            SELECT id, title, heading, text, source_url, tier, area,
                   1 - (embedding <=> %s) AS score
            FROM passages
            WHERE tier && %s::text[]
            ORDER BY embedding <=> %s
            LIMIT %s
        """
        vector = list(embedding)
        with self.connect() as conn:
            rows = conn.execute(sql, (vector, list(tiers), vector, top_k)).fetchall()
        passages: list[ScoredPassage] = []
        for row in rows:
            score = max(0.0, min(1.0, float(row[7])))
            passages.append(
                ScoredPassage(
                    id=row[0],
                    title=row[1],
                    heading=row[2],
                    text=row[3],
                    source_url=row[4],
                    score=score,
                    tier=tuple(row[5]),
                    area=row[6],
                )
            )
        return passages
