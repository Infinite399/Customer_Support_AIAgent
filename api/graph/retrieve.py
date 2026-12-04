"""RAG node. One call to retrieve_grounded, which already rewrites the query once.

The graph does not search a second time. A failed gate is recorded here and the
edge after this node sends policy questions to escalation.
"""

from __future__ import annotations

from time import perf_counter
from typing import Callable

from api.graph.events import emit_step, emit_tool
from api.graph.state import TurnState, utcnow
from api.rag.models import GroundingResult


def run_retrieval(
    state: TurnState,
    retrieve: Callable[..., GroundingResult | dict],
    get_tier_docs: Callable[..., dict] | None = None,
) -> dict:
    session = state["session"]
    emit_step("retrieve", "started")
    started = perf_counter()
    if get_tier_docs is not None:
        try:
            docs = get_tier_docs(query=state["user_text"], tier=session.get("subscription_tier"))
        except Exception:
            latency = int((perf_counter() - started) * 1000)
            emit_tool("get_tier_docs", "failed", latency)
            emit_step("retrieve", "failed")
            return {"escalation_reason": "tool_unavailable", "failed_tool": "the help center", "grounding": None}
        latency = int((perf_counter() - started) * 1000)
        if docs.get("status") == "failed":
            emit_tool("get_tier_docs", "failed", latency)
            emit_step("retrieve", "failed")
            return {"escalation_reason": "tool_unavailable", "failed_tool": "the help center", "grounding": None}
        emit_tool("get_tier_docs", "succeeded", latency)
        session = {
            **session,
            "tool_results": [
                *(session.get("tool_results") or []),
                {
                    "name": "get_tier_docs",
                    "args": {"query": state["user_text"], "tier": session.get("subscription_tier")},
                    "result": docs,
                    "status": "succeeded",
                    "latency_ms": latency,
                    "created_at": utcnow().isoformat(),
                },
            ],
        }
    try:
        raw = retrieve(
            state["user_text"],
            tier=session.get("subscription_tier"),
            contract_status=session.get("contract_status"),
        )
    except Exception:
        latency = int((perf_counter() - started) * 1000)
        emit_tool("search_knowledge", "failed", latency, gate="fail")
        emit_step("retrieve", "failed")
        return {"escalation_reason": "tool_unavailable", "failed_tool": "the help center", "grounding": None}
    latency = int((perf_counter() - started) * 1000)
    grounding = _as_dict(raw)
    gate = "pass" if grounding.get("confident") else "fail"
    emit_tool("search_knowledge", "succeeded", latency, gate=gate)
    emit_step("retrieve", "completed")
    retrievals = [
        *(session.get("retrievals") or []),
        {
            "query": grounding.get("query"),
            "passage_ids": [item["id"] for item in grounding.get("passages") or []],
            "top_score": grounding.get("top_score"),
            "gate": grounding.get("gate"),
            **({"method": grounding["method"]} if grounding.get("method") else {}),
        },
    ]
    reason = state.get("escalation_reason")
    # A permitted action can continue from tool results when the article is missing.
    # A policy question, a contradiction, or a down index cannot.
    if not grounding.get("confident"):
        found = grounding.get("reason") or "low_confidence"
        if found in {"policy_conflict", "out_of_scope", "tool_unavailable"} or not state.get("action"):
            reason = found
    return {
        "session": {**session, "retrievals": retrievals},
        "grounding": grounding,
        "escalation_reason": reason,
    }


def _as_dict(result: GroundingResult | dict) -> dict:
    if isinstance(result, dict):
        return result
    return {
        "confident": result.confident,
        "gate": result.gate,
        "reason": result.reason,
        "query": result.query,
        "top_score": result.top_score,
        "attempts": result.attempts,
        "article_title": result.article_title,
        "passages": [passage.as_dict() for passage in result.passages],
        "error": result.error,
    }
