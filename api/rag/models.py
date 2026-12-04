"""Values the turn loop can store on a retrieval trace."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

GateStatus = Literal["pass", "fail"]
# tool_unavailable covers a down index or a judge that did not return a verdict.
EscalationReason = Literal["low_confidence", "out_of_scope", "policy_conflict", "tool_unavailable"]

# Customer copy from AGENT.md. Used only after the gate fails. Not a generated reply.
UNGROUNDED_REFUSAL = (
    "I don't have a confirmed answer for that in the help center. "
    "I can connect you with a specialist, and I'll include what we already checked."
)


@dataclass(frozen=True)
class Chunk:
    """One index record before it has a vector."""

    content_hash: str
    source_path: str
    title: str
    heading: str
    tier: tuple[str, ...]
    area: str
    source_url: str
    text: str

    @property
    def id(self) -> str:
        return self.content_hash


@dataclass(frozen=True)
class ScoredPassage:
    """A hit from search_knowledge. score is cosine similarity, higher is closer."""

    id: str
    title: str
    heading: str
    text: str
    source_url: str
    score: float
    tier: tuple[str, ...]
    area: str

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "heading": self.heading,
            "text": self.text,
            "source_url": self.source_url,
            "score": self.score,
            "tier": list(self.tier),
            "area": self.area,
        }


@dataclass(frozen=True)
class JudgeVerdict:
    """Secondary check. A neighboring topic sets answers to false."""

    answers: bool
    contradicts: bool
    out_of_scope: bool


@dataclass(frozen=True)
class GroundingResult:
    """What the agent reads after retrieval.

    confident is the flag. It is true only when every passage check in the gate passed.
    Account facts still have to come from tools. This result does not check them.
    """

    confident: bool
    gate: GateStatus
    reason: EscalationReason | None
    query: str
    rewritten_query: str | None
    passages: tuple[ScoredPassage, ...]
    top_score: float | None
    attempts: int
    error: str | None = None

    @property
    def article_title(self) -> str | None:
        """Title to cite when confident. None when the gate failed."""
        if not self.confident or not self.passages:
            return None
        return self.passages[0].title

    def to_trace(self) -> dict[str, object]:
        """Drawer fields for this retrieval. Scores stay out of the customer transcript."""
        return {
            "query": self.query,
            "top_score": self.top_score,
            "passage_ids": [passage.id for passage in self.passages],
            "gate": self.gate,
            "reason": self.reason,
            "confident": self.confident,
        }
