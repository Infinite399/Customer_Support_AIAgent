"""Lexical retrieval used only when no API key is configured.

Scores are word overlap, not cosine similarity. The trace marks method as lexical.
When OPENAI_API_KEY is set, the app calls retrieve_grounded instead.
"""

from __future__ import annotations

from pathlib import Path

from api.rag.chunk import load_corpus
from api.rag.models import ScoredPassage
from api.rag.search import tiers_for_filter

_STOP = {
    "the", "and", "for", "you", "your", "can", "are", "not", "with", "that", "this",
    "what", "how", "does", "do", "is", "on", "my", "am", "a", "an", "to", "of", "i",
}
_ROOT = Path(__file__).resolve().parents[2] / "corpus"


def offline_retrieve(question: str, *, tier: str | None = None, contract_status: str | None = None) -> dict:
    allowed = set(tiers_for_filter(tier))
    words = _words(question)
    ranked: list[tuple[float, object]] = []
    for chunk in load_corpus(_ROOT):
        if not set(chunk.tier) & allowed:
            continue
        ranked.append((_overlap(words, _words(chunk.text)), chunk))
    ranked.sort(key=lambda item: item[0], reverse=True)
    top = ranked[:4]
    passages = tuple(_passage(score, chunk) for score, chunk in top if score > 0)
    top_score = passages[0].score if passages else 0.0
    confident = bool(passages) and top_score >= 0.67
    return {
        "confident": confident,
        "gate": "pass" if confident else "fail",
        "reason": None if confident else "low_confidence",
        "query": question,
        "top_score": top_score,
        "attempts": 1,
        "article_title": passages[0].title if confident else None,
        "passages": [passage.as_dict() for passage in passages],
        "error": None,
        "method": "lexical",
    }


def _passage(score: float, chunk) -> ScoredPassage:
    return ScoredPassage(
        id=chunk.id,
        title=chunk.title,
        heading=chunk.heading,
        text=chunk.text,
        source_url=chunk.source_url,
        score=score,
        tier=chunk.tier,
        area=chunk.area,
    )


def _words(text: str) -> set[str]:
    cleaned = "".join(char.lower() if char.isalnum() else " " for char in text)
    return {word for word in cleaned.split() if len(word) > 2 and word not in _STOP}


def _overlap(question: set[str], passage: set[str]) -> float:
    if not question:
        return 0.0
    hits = 0
    for word in question:
        if word in passage or any(token.startswith(word) for token in passage):
            hits += 1
    return hits / len(question)
