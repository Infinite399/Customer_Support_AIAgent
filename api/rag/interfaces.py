"""Narrow protocols so the gate can run against fakes in tests and live clients in the app."""

from __future__ import annotations

from typing import Protocol, Sequence

from api.rag.models import JudgeVerdict, ScoredPassage


class Embedder(Protocol):
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Return one vector per text, in the same order."""


class PassageIndex(Protocol):
    def search(
        self,
        embedding: Sequence[float],
        tiers: Sequence[str],
        top_k: int,
    ) -> list[ScoredPassage]:
        """Nearest passages whose tier overlaps `tiers`, highest similarity first."""


class GroundingJudge(Protocol):
    def judge(self, question: str, passages: Sequence[ScoredPassage]) -> JudgeVerdict:
        """Say whether the passages answer the question, contradict, or are off-domain."""


class QueryRewriter(Protocol):
    def rewrite(self, question: str, *, tier: str | None, contract_status: str | None) -> str:
        """Narrow the customer wording once. Do not drop the customer's words."""
