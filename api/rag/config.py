"""Shared retrieval settings. Defaults match DECISIONS.md and ARCHITECTURE.md."""

from __future__ import annotations

import os

EMBEDDING_DIM = 1536
DEFAULT_EMBEDDING_MODEL = "text-embedding-3-small"
DEFAULT_MIN_SCORE = 0.72
DEFAULT_TOP_K = 4
DEFAULT_LLM_TIMEOUT_MS = 12_000
MAX_CHUNK_TOKENS = 500
CHUNK_OVERLAP_TOKENS = 80
MIN_SECTION_TOKENS = 40
# cl100k_base is the tokenizer family used by text-embedding-3-small.
TOKEN_ENCODING = "cl100k_base"
ALLOWED_TIERS = ("free", "pro", "enterprise", "all")


def embedding_model() -> str:
    return os.environ.get("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL) or DEFAULT_EMBEDDING_MODEL


def chat_model() -> str:
    model = os.environ.get("CHAT_MODEL", "").strip()
    if not model:
        raise RuntimeError("CHAT_MODEL is not set")
    return model


def min_score() -> float:
    raw = os.environ.get("MIN_SCORE", str(DEFAULT_MIN_SCORE))
    score = float(raw)
    if not 0.0 <= score <= 1.0:
        raise RuntimeError("MIN_SCORE must be between 0 and 1")
    return score


def llm_timeout_seconds() -> float:
    raw = os.environ.get("LLM_TIMEOUT_MS", str(DEFAULT_LLM_TIMEOUT_MS))
    return max(float(raw) / 1000.0, 0.1)


def database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set")
    return url


def openai_api_key() -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not set")
    return key
