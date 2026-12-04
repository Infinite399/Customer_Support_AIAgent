"""Final response. Template copy from tool results and passages that cleared the gate.

The live model can replace `compose_reply` later. It must not add a policy claim
that the grounding dict did not mark confident, or an account fact with no tool result.
"""

from __future__ import annotations

import re

from api.graph.events import emit
from api.graph.state import TurnState, append_message, last_success, summary_for, utcnow
from api.rag.models import UNGROUNDED_REFUSAL

FALLBACK_REPLY = (
    "I hit a temporary problem finishing that reply. "
    "Your place in this conversation is saved. You can send the question again, "
    "or I can escalate with what we already collected."
)


def run_reply(state: TurnState) -> dict:
    session = state["session"]
    reply, pending, commitment = compose_reply(state)
    if pending is not None:
        session = {**session, "pending_action": pending}
    elif state.get("confirmed"):
        session = {**session, "pending_action": None}
    session = append_message(session, role="assistant", content=reply, channel=state.get("channel") or "chat")
    session = {
        **session,
        "summary": summary_for(session, state.get("user_text") or "", commitment),
        "last_message_at": utcnow().isoformat(),
        "active_turn_id": None,
        "open_request": session.get("open_request") if state.get("route") == "clarify" else None,
    }
    emit({"type": "token", "text": reply})
    return {"session": session, "reply": reply}


def compose_reply(state: TurnState) -> tuple[str, dict | None, str]:
    """Return the customer text, a pending action if one is being proposed, and the summary commitment."""
    if state.get("cancelled"):
        return "Stopped there. Your place in this conversation is saved.", None, "interrupted"
    session = state["session"]
    escalation = session.get("escalation")
    if escalation:
        return _escalation_reply(state, escalation["reason"]), None, f"escalated {escalation['reason']}"
    if state.get("clarify"):
        return state["clarify"], None, "waiting for one detail"
    if state.get("needs_account") and session.get("identity_status") != "verified":
        return (
            "I couldn't verify that account. Send the email and the last 4 digits one more time.",
            None,
            "waiting for identity",
        )
    if state.get("block_reason"):
        return f"{state['block_reason']} I can hand this to a specialist.", None, "blocked"
    completed = _completed_action(session)
    ran_action = "execute_action" in (state.get("tools_this_turn") or [])
    if state.get("confirmed") and ran_action and completed:
        code = completed.get("confirmation_code")
        summary = completed.get("summary") or "That's done."
        return f"{summary} Confirmation code {code}.", None, f"completed {state.get('action')} {code}"
    if state.get("action") and not state.get("confirmed") and _offer_action(state):
        pending = {
            "action": state["action"],
            "params": dict(state.get("params") or {}),
            "idempotency_key": f"{session['session_id']}:{state['action']}:{state['turn_id']}",
        }
        return _confirmation_ask(state), pending, f"waiting to confirm {state['action']}"
    fact = _subscription_sentence(session)
    if state.get("route") == "account" and fact:
        return f"{fact} That is the subscription on this account.", None, "answered from the account tools"
    grounding = state.get("grounding") or {}
    if grounding.get("confident"):
        sentence = _passage_sentence(grounding)
        title = grounding.get("article_title") or (grounding.get("passages") or [{}])[0].get("title")
        return (
            f'{sentence} According to "{title}". I can connect you with a specialist if you need this reviewed.',
            None,
            "answered from the help center",
        )
    return UNGROUNDED_REFUSAL, None, "no grounded answer"


def _escalation_reply(state: TurnState, reason: str) -> str:
    parts: list[str] = []
    fact = _subscription_sentence(state["session"])
    if fact and reason == "low_confidence":
        parts.append(fact)
    if reason == "low_confidence":
        parts.append(UNGROUNDED_REFUSAL)
    elif reason == "policy_conflict":
        parts.append("The help center articles disagree, so I won't choose one.")
    elif reason == "tool_unavailable":
        label = state.get("failed_tool") or "that step"
        parts.append(f"I couldn't reach {label} just now.")
    parts.append(_handoff_line(state))
    return " ".join(parts)


def _handoff_line(state: TurnState) -> str:
    tier = state["session"].get("subscription_tier") or "account"
    words = _redact_secret(state.get("user_text") or "that request").split()
    topic = " ".join(words[:12]).rstrip(".!?")
    return (
        "I'm going to hand this to a specialist so we don't guess. "
        f"They'll have your {tier} status and the question about {topic}."
    )


def _confirmation_ask(state: TurnState) -> str:
    session = state["session"]
    tier = session.get("subscription_tier") or "account"
    who = session.get("customer_id") or "this account"
    action = _action_phrase(state.get("action"), state.get("params") or {})
    cited = ""
    grounding = state.get("grounding") or {}
    if grounding.get("confident") and grounding.get("article_title"):
        cited = f' According to "{grounding["article_title"]}".'
    return f"I can {action} on the {tier} account {who}.{cited} Should I go ahead?"


def _action_phrase(action: str | None, params: dict) -> str:
    if action == "send_password_reset":
        return "send a password reset"
    if action == "resend_invoice":
        return "resend that invoice"
    if action == "update_seat_count":
        return f"update the seat count to {params.get('seats')}"
    return "make that change"


def _offer_action(state: TurnState) -> bool:
    session = state["session"]
    if session.get("identity_status") != "verified":
        return False
    if state.get("block_reason"):
        return False
    action = state.get("action")
    tier = session.get("subscription_tier")
    contract = session.get("contract_status")
    if action == "send_password_reset":
        return True
    if action == "resend_invoice":
        return tier in {"pro", "enterprise"} and contract == "active"
    if action == "update_seat_count":
        return tier == "enterprise" and contract == "active"
    return False


def _completed_action(session: dict) -> dict | None:
    record = last_success(session, "execute_action")
    if not record:
        return None
    result = record.get("result") or {}
    if result.get("status") != "completed":
        return None
    return result


def _subscription_sentence(session: dict) -> str | None:
    record = last_success(session, "get_subscription")
    if not record:
        return None
    result = record.get("result") or {}
    tier = result.get("tier")
    renews = result.get("renews_on")
    if not tier:
        return None
    if renews:
        return f"Your plan is {tier} and renews on {renews}."
    return f"Your plan is {tier}."


def _redact_secret(text: str) -> str:
    return re.sub(r"(?<!\d)\d{4}(?!\d)", "[redacted]", text)


def _passage_sentence(grounding: dict) -> str:
    passages = grounding.get("passages") or []
    if not passages:
        return "The help center has a matching article."
    text = passages[0].get("text") or ""
    body = text.split("\n\n", 1)[-1].strip()
    sentence = re.split(r"(?<=[.!?])\s", body, maxsplit=1)[0]
    return sentence or "The help center has a matching article."
