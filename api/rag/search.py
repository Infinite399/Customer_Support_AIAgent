"""Single search_knowledge call. This does not decide whether the answer is grounded."""

from __future__ import annotations

from api.rag.config import ALLOWED_TIERS, DEFAULT_TOP_K
from api.rag.interfaces import Embedder, PassageIndex
from api.rag.models import ScoredPassage


def tiers_for_filter(tier: str | None) -> tuple[str, ...]:
    """Match the session tier and passages tagged all.

    Rules that every plan must be allowed to read are tagged all. A procedure
    that only one plan can run is tagged with that plan, so the filter hides it
    from the others. An unknown tier searches all-tagged passages only.
    """
    if tier is None:
        return ("all",)
    if tier not in ALLOWED_TIERS or tier == "all":
        raise ValueError(f"tier must be free, pro, or enterprise, not {tier}")
    return (tier, "all")


def search_knowledge(
    query: str,
    tier: str | None = None,
    top_k: int = DEFAULT_TOP_K,
    *,
    embedder: Embedder,
    index: PassageIndex,
) -> list[ScoredPassage]:
    """Return id, title, text, source url, and cosine similarity, plus heading and tier.

    A result is not permission to answer from memory. The gate is a separate call.
    """
    if top_k < 1:
        raise ValueError("top_k must be at least 1")
    cleaned = query.strip()
    if not cleaned:
        return []
    vectors = embedder.embed([cleaned])
    if len(vectors) != 1:
        raise RuntimeError("embedder did not return one query vector")
    return index.search(vectors[0], tiers_for_filter(tier), top_k)
