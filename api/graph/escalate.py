"""Escalation node. Stores the handoff packet and emits it for the drawer.

The customer sentence is written by the reply node, which always runs after this one.
"""

from __future__ import annotations

import re

from api.graph.events import emit
from api.graph.state import TurnState


def run_escalation(state: TurnState) -> dict:
    session = state["session"]
    reason = state.get("escalation_reason") or "low_confidence"
    titles = []
    grounding = state.get("grounding") or {}
    for passage in grounding.get("passages") or []:
        title = passage.get("title")
        if title and title not in titles:
            titles.append(title)
    packet = {
        "reason": reason,
        "customer_id": session.get("customer_id") or "unverified",
        "tier": session.get("subscription_tier"),
        "contract_status": session.get("contract_status"),
        "request": _one_sentence(_redact(state.get("user_text") or "")),
        "tools": [{"name": item["name"], "status": item["status"]} for item in session.get("tool_results") or []],
        "passage_titles": titles,
        "unresolved": _redact(state.get("user_text") or ""),
    }
    emit({"type": "escalation", "packet": packet})
    return {
        "escalation_reason": reason,
        "session": {**session, "escalation": {"reason": reason, "handoff_packet": packet}},
    }


def _redact(text: str) -> str:
    return re.sub(r"(?<!\d)\d{4}(?!\d)", "[redacted]", text)


def _one_sentence(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        return ""
    for mark in (".", "?", "!"):
        index = cleaned.find(mark)
        if index != -1:
            return cleaned[: index + 1]
    return cleaned
