"""Confidence gate from AGENT.md.

All of these have to pass: top score at or above MIN_SCORE, a passage that
actually answers the question, and no contradiction between the top two.
A score miss or a near-topic miss rewrites the query once. A contradiction
escalates as policy_conflict without a second search. A second miss escalates
as low_confidence or out_of_scope.

confident does not check account facts. Those come from tools when the reply is written.
"""

from __future__ import annotations

from dataclasses import dataclass

from api.rag.config import DEFAULT_TOP_K, min_score
from api.rag.interfaces import Embedder, GroundingJudge, PassageIndex, QueryRewriter
from api.rag.models import EscalationReason, GroundingResult, JudgeVerdict, ScoredPassage
from api.rag.rewrite import ContextualRewriter
from api.rag.search import search_knowledge


@dataclass(frozen=True)
class _Assessment:
    passed: bool
    reason: EscalationReason | None
    retryable: bool


def retrieve_grounded(
    question: str,
    *,
    tier: str | None = None,
    contract_status: str | None = None,
    top_k: int = DEFAULT_TOP_K,
    score_bar: float | None = None,
    embedder: Embedder | None = None,
    index: PassageIndex | None = None,
    judge: GroundingJudge | None = None,
    rewriter: QueryRewriter | None = None,
) -> GroundingResult:
    """Search, gate, and rewrite at most once.

    The turn loop should call this, not search_knowledge alone. Pass tier from
    the session when identity is verified. Pass None before that; only passages
    tagged all are searched.
    """
    bar = min_score() if score_bar is None else score_bar
    embedder, index, judge = _clients(embedder, index, judge)
    rewriter = rewriter or ContextualRewriter()
    utterance = question.strip()
    if not utterance:
        return _result(
            confident=False,
            reason="low_confidence",
            query="",
            rewritten_query=None,
            passages=(),
            attempts=0,
        )

    narrowed: str | None = None
    current = utterance
    for attempt in (1, 2):
        embedded = compose_query(current, tier, contract_status)
        try:
            passages = search_knowledge(embedded, tier, top_k, embedder=embedder, index=index)
        except Exception as exc:
            return _unavailable(embedded, narrowed, attempt, exc)
        try:
            assessment = assess(utterance, passages, bar, judge)
        except Exception as exc:
            return _unavailable(embedded, narrowed, attempt, exc)
        if assessment.passed or not assessment.retryable or attempt == 2:
            return _result(
                confident=assessment.passed,
                reason=None if assessment.passed else assessment.reason,
                query=embedded,
                rewritten_query=narrowed,
                passages=tuple(passages),
                attempts=attempt,
            )
        narrowed = rewriter.rewrite(utterance, tier=tier, contract_status=contract_status)
        if narrowed.strip() == utterance:
            return _result(
                confident=False,
                reason=assessment.reason,
                query=embedded,
                rewritten_query=None,
                passages=tuple(passages),
                attempts=attempt,
            )
        current = narrowed

    raise RuntimeError("retrieval ended without a gate decision")


def assess(
    question: str,
    passages: list[ScoredPassage],
    score_bar: float,
    judge: GroundingJudge,
) -> _Assessment:
    """Apply the score bar, then the model check. The judge is skipped when the score fails."""
    top = passages[0].score if passages else None
    if top is None or top < score_bar:
        return _Assessment(False, "low_confidence", True)
    verdict = judge.judge(question, passages)
    return _from_verdict(verdict, len(passages))


def compose_query(question: str, tier: str | None, contract_status: str | None) -> str:
    """The embedded query is the utterance plus the tier and contract status we know."""
    lines = [question.strip()]
    if tier:
        lines.append(f"Subscription tier: {tier}")
    if contract_status:
        lines.append(f"Contract status: {contract_status}")
    return "\n".join(lines)


def _from_verdict(verdict: JudgeVerdict, passage_count: int) -> _Assessment:
    # out_of_scope and policy_conflict stop here. Rewriting would only hide the conflict.
    if verdict.out_of_scope and not verdict.answers:
        return _Assessment(False, "out_of_scope", False)
    if verdict.contradicts and passage_count >= 2:
        return _Assessment(False, "policy_conflict", False)
    if not verdict.answers:
        return _Assessment(False, "low_confidence", True)
    return _Assessment(True, None, False)


def _clients(
    embedder: Embedder | None,
    index: PassageIndex | None,
    judge: GroundingJudge | None,
) -> tuple[Embedder, PassageIndex, GroundingJudge]:
    if embedder is None:
        from api.rag.embed import OpenAIEmbedder

        embedder = OpenAIEmbedder.from_env()
    if index is None:
        from api.rag.store import PgVectorStore

        index = PgVectorStore.from_env()
    if judge is None:
        from api.rag.judge import OpenAIGroundingJudge

        judge = OpenAIGroundingJudge.from_env()
    return embedder, index, judge


def _unavailable(query: str, rewritten: str | None, attempts: int, exc: Exception) -> GroundingResult:
    return _result(
        confident=False,
        reason="tool_unavailable",
        query=query,
        rewritten_query=rewritten,
        passages=(),
        attempts=attempts,
        error=exc.__class__.__name__,
    )


def _result(
    *,
    confident: bool,
    reason: EscalationReason | None,
    query: str,
    rewritten_query: str | None,
    passages: tuple[ScoredPassage, ...],
    attempts: int,
    error: str | None = None,
) -> GroundingResult:
    top = passages[0].score if passages else None
    return GroundingResult(
        confident=confident,
        gate="pass" if confident else "fail",
        reason=reason,
        query=query,
        rewritten_query=rewritten_query,
        passages=passages,
        top_score=top,
        attempts=attempts,
        error=error,
    )
