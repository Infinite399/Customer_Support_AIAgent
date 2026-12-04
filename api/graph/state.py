"""Turn state and the session row the graph reads and writes.

Chat and voice pass the same session dict. The graph returns an updated copy.
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Literal, TypedDict

RouteName = Literal["faq", "account", "action", "clarify", "out_of_scope"]
READ_TOOLS = ("verify_identity", "get_subscription", "get_contract")


class TurnState(TypedDict, total=False):
    """One customer turn. `session` is the durable record. The other keys die with the turn."""

    session: dict
    turn_id: str
    user_text: str
    channel: str
    route: RouteName
    needs_account: bool
    needs_policy: bool
    action: str | None
    params: dict
    confirmed: bool
    claimed_email: str | None
    claimed_secret: str | None
    clarify: str | None
    escalation_reason: str | None
    failed_tool: str | None
    block_reason: str | None
    grounding: dict | None
    tools_this_turn: list[str]
    reply: str
    cancelled: bool


def new_session(session_id: str, *, channel: str = "chat") -> dict:
    """Empty session in the shape from AGENT.md."""
    return {
        "session_id": session_id,
        "channel": channel,
        "customer_id": None,
        "identity_status": "unverified",
        "subscription_tier": None,
        "contract_status": None,
        "summary": "",
        "messages": [],
        "tool_results": [],
        "retrievals": [],
        "pending_action": None,
        "escalation": None,
        "last_message_at": None,
        "active_turn_id": None,
    }


def start_state(session: dict, text: str, *, turn_id: str, channel: str) -> TurnState:
    """Copy the session so a turn cannot mutate the caller's object."""
    return {
        "session": deepcopy(session),
        "turn_id": turn_id,
        "user_text": text.strip(),
        "channel": channel,
        "route": "faq",
        "needs_account": False,
        "needs_policy": False,
        "action": None,
        "params": {},
        "confirmed": False,
        "claimed_email": None,
        "claimed_secret": None,
        "clarify": None,
        "escalation_reason": None,
        "failed_tool": None,
        "block_reason": None,
        "grounding": None,
        "tools_this_turn": [],
        "reply": "",
        "cancelled": False,
    }


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def is_fresh(session: dict, tool_name: str, now: datetime, ttl: timedelta) -> bool:
    """True when this session already holds a successful result newer than the TTL."""
    for record in reversed(session.get("tool_results") or []):
        if record.get("name") != tool_name or record.get("stale"):
            continue
        if record.get("status") != "succeeded":
            return False
        created = record.get("created_at")
        if not created:
            return False
        return now - parse_time(created) <= ttl
    return False


def last_success(session: dict, tool_name: str) -> dict | None:
    for record in reversed(session.get("tool_results") or []):
        if record.get("name") == tool_name and record.get("status") == "succeeded" and not record.get("stale"):
            return record
    return None


def identity_failures(session: dict) -> int:
    """Wrong-secret attempts since the last success. Transport errors are not counted."""
    count = 0
    for record in session.get("tool_results") or []:
        if record.get("name") != "verify_identity":
            continue
        if record.get("status") == "succeeded":
            count = 0
        elif record.get("status") == "failed" and not record.get("transport_error"):
            count += 1
    return count


def remembered_email(session: dict) -> str | None:
    for record in reversed(session.get("tool_results") or []):
        if record.get("name") != "verify_identity":
            continue
        email = (record.get("args") or {}).get("claimed_email")
        if email:
            return str(email)
    return None


def append_message(session: dict, *, role: str, content: str, channel: str, interrupted: bool = False) -> dict:
    messages = [
        *(session.get("messages") or []),
        {"role": role, "content": content, "channel": channel, "interrupted": interrupted},
    ]
    return {**session, "messages": messages}


def summary_for(session: dict, user_text: str, commitment: str) -> str:
    """Rolling summary, capped at 80 words. Tier, open request, and any commitment."""
    tier = session.get("subscription_tier") or "unverified"
    contract = session.get("contract_status")
    parts = [f"Tier {tier}."]
    if contract:
        parts.append(f"Contract {contract}.")
    parts.append(f"Request: {user_text.strip()}")
    if commitment:
        parts.append(f"Commitment: {commitment}")
    return " ".join(" ".join(parts).split()[:80])
