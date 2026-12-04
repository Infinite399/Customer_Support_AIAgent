"""Router. Classify the turn, then decide whether tools or retrieval may run.

Missing slots become one question and the tools stay idle. A pending action runs
only when this message is an explicit yes and nothing else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta

from api.graph.state import (
    TurnState,
    append_message,
    identity_failures,
    is_fresh,
    remembered_email,
    utcnow,
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET = re.compile(r"(?<!\d)(\d{4})(?!\d)")
_YES = re.compile(r"^(yes( please)?|yeah|yep|ok|okay|go ahead|please do|confirm|do it)[.!]?$", re.I)
_HUMAN = re.compile(r"\b(human|real person|specialist|talk to (a )?person)\b", re.I)
_OUT = re.compile(r"\b(medical|lawyer|legal advice|diagnos(?:e|is))\b", re.I)
_SEATS = re.compile(r"\b(\d+)\s+seats?\b", re.I)


@dataclass(frozen=True)
class RouteDecision:
    route: str
    needs_account: bool
    needs_policy: bool
    intent: str
    action: str | None = None
    params: dict | None = None
    confirmed: bool = False
    clarify: str | None = None
    escalation_reason: str | None = None
    email: str | None = None
    secret: str | None = None


def router(state: TurnState, *, tool_ttl: timedelta, now=utcnow) -> dict:
    """Understand the turn and record the customer message. Does not call tools."""
    session = {**state["session"], "escalation": None}
    decision = decide(state["user_text"], session, tool_ttl=tool_ttl, now=now)
    if session.get("pending_action") and not decision.confirmed:
        session = {**session, "pending_action": None}
    if decision.route == "clarify":
        open_request = {
            "route": decision.intent,
            "action": decision.action,
            "params": dict(decision.params or {}),
            "needs_policy": decision.needs_policy,
            "email": decision.email,
            "asked": decision.clarify,
        }
    else:
        open_request = None
    channel = _merge_channel(session.get("channel"), state["channel"], bool(session.get("messages")))
    session = append_message(session, role="user", content=state["user_text"], channel=state["channel"])
    session = {**session, "channel": channel, "active_turn_id": state["turn_id"], "open_request": open_request}
    return {
        "session": session,
        "route": decision.route,
        "needs_account": decision.needs_account,
        "needs_policy": decision.needs_policy,
        "action": decision.action,
        "params": dict(decision.params or {}),
        "confirmed": decision.confirmed,
        "claimed_email": decision.email,
        "claimed_secret": decision.secret,
        "clarify": decision.clarify,
        "escalation_reason": decision.escalation_reason,
    }


def decide(text: str, session: dict, *, tool_ttl: timedelta, now=utcnow) -> RouteDecision:
    """Fixed categories from AGENT.md. A model classifier can replace `classify_text` later."""
    base = classify_text(text, session)
    if base.escalation_reason or base.route in {"faq", "clarify", "out_of_scope"}:
        return base
    return _require_slots(base, text, session, tool_ttl=tool_ttl, now=now)


def classify_text(text: str, session: dict) -> RouteDecision:
    raw = text.strip()
    lower = raw.lower()
    email = _first(_EMAIL, raw)
    secret = _first(_SECRET, raw)
    if _HUMAN.search(lower):
        return _decision("out_of_scope", False, False, escalation_reason="customer_requested", email=email, secret=secret)
    if _OUT.search(lower):
        return _decision("out_of_scope", False, False, escalation_reason="out_of_scope", email=email, secret=secret)
    pending = session.get("pending_action")
    if pending and _YES.match(lower):
        return _decision(
            "action",
            True,
            False,
            action=pending["action"],
            params=dict(pending.get("params") or {}),
            confirmed=True,
            email=email,
            secret=secret,
        )
    continued = _continue_open_request(session, raw, email, secret)
    if continued is not None:
        return continued
    if "resend" in lower and "invoice" in lower:
        invoice_id = "last_month" if "last month" in lower else None
        return _decision(
            "action",
            True,
            True,
            action="resend_invoice",
            params={"invoice_id": invoice_id} if invoice_id else {},
            email=email,
            secret=secret,
        )
    if "password" in lower and "reset" in lower:
        return _decision(
            "action",
            True,
            True,
            action="send_password_reset",
            params={},
            email=email,
            secret=secret,
        )
    if re.search(r"\bseats?\b", lower) and re.search(r"\b(add|change|update|increase|decrease)\b", lower):
        # "Can I add seats?" is a policy question. "Add 3 seats" is a request to act.
        if "can i" in lower or lower.startswith("do you"):
            return _decision("faq", False, True, email=email, secret=secret)
        match = _SEATS.search(lower)
        params = {"seats": int(match.group(1))} if match else {}
        return _decision("action", True, True, action="update_seat_count", params=params, email=email, secret=secret)
    if re.search(r"\b(what plan|which plan|my plan|plan am i)\b", lower):
        return _decision("account", True, False, email=email, secret=secret)
    return _decision("faq", False, True, email=email, secret=secret)


def _require_slots(base: RouteDecision, text: str, session: dict, *, tool_ttl: timedelta, now) -> RouteDecision:
    """Ask one question when identity or an action slot is missing. Do not call tools yet."""
    if base.action == "resend_invoice" and not (base.params or {}).get("invoice_id"):
        return _clarify(base, "Which invoice should I resend?")
    if base.action == "update_seat_count" and not (base.params or {}).get("seats"):
        return _clarify(base, "What should the new seat total be?")
    if _identity_is_fresh(base, session, tool_ttl=tool_ttl, now=now):
        return base
    if session.get("identity_status") == "failed" and identity_failures(session) >= 2:
        email = (base.email or "").lower()
        previous = (remembered_email(session) or "").lower()
        if not email or email == previous:
            return _decision(
                "out_of_scope",
                False,
                False,
                escalation_reason="identity_failed",
                email=base.email,
                secret=base.secret,
            )
    email = base.email or remembered_email(session)
    if not email:
        return _clarify(base, "What email is on the account?")
    if not base.secret:
        return _clarify(base, "What are the last 4 digits of the payment method on that account?")
    return _decision(
        base.route,
        base.needs_account,
        base.needs_policy,
        action=base.action,
        params=base.params,
        confirmed=base.confirmed,
        email=email,
        secret=base.secret,
    )


def _identity_is_fresh(decision: RouteDecision, session: dict, *, tool_ttl: timedelta, now) -> bool:
    if session.get("identity_status") != "verified":
        return False
    if not is_fresh(session, "verify_identity", now(), tool_ttl):
        return False
    claimed = (decision.email or "").lower()
    previous = (remembered_email(session) or "").lower()
    return not claimed or not previous or claimed == previous


def _continue_open_request(session: dict, raw: str, email: str | None, secret: str | None) -> RouteDecision | None:
    """The previous turn asked for one missing slot. This message fills that slot."""
    open_request = session.get("open_request")
    if not open_request:
        return None
    params = dict(open_request.get("params") or {})
    asked = open_request.get("asked") or ""
    if "Which invoice" in asked:
        params["invoice_id"] = raw.strip()
    if "seat total" in asked:
        match = re.search(r"\d+", raw)
        if match:
            params["seats"] = int(match.group(0))
    return _decision(
        open_request.get("route") or "account",
        True,
        bool(open_request.get("needs_policy")),
        action=open_request.get("action"),
        params=params,
        email=email or open_request.get("email"),
        secret=secret,
    )


def _decision(route: str, needs_account: bool, needs_policy: bool, **kwargs) -> RouteDecision:
    return RouteDecision(route, needs_account, needs_policy, intent=kwargs.pop("intent", route), **kwargs)


def _clarify(base: RouteDecision, question: str) -> RouteDecision:
    return _decision(
        "clarify",
        False,
        False,
        intent=base.intent,
        action=base.action,
        params=base.params,
        clarify=question,
        email=base.email,
        secret=base.secret,
    )


def _first(pattern: re.Pattern[str], text: str) -> str | None:
    match = pattern.search(text)
    if not match:
        return None
    return match.group(1) if match.lastindex else match.group(0)


def _merge_channel(current: str | None, turn_channel: str, has_messages: bool) -> str:
    if not has_messages or current in {None, "", turn_channel}:
        return turn_channel
    return "mixed"
