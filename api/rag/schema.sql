-- Passages for the support-policy index. Sessions and traces are separate tables.
-- Embedding width matches text-embedding-3-small. A different model needs a new column.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS passages (
    id TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL UNIQUE,
    source_path TEXT NOT NULL,
    title TEXT NOT NULL,
    heading TEXT NOT NULL,
    tier TEXT[] NOT NULL,
    area TEXT NOT NULL,
    source_url TEXT NOT NULL,
    text TEXT NOT NULL,
    embedding vector(1536) NOT NULL
);

CREATE INDEX IF NOT EXISTS passages_embedding_hnsw
    ON passages USING hnsw (embedding vector_cosine_ops);

CREATE INDEX IF NOT EXISTS passages_tier_gin
    ON passages USING gin (tier);
