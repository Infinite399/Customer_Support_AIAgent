"""Tool executor. Runs verify, subscription, contract, then a confirmed action.

Each tool emits a step before the call and a tool event after it. A fresh result
is skipped. execute_action is unreachable on the turn that first proposes the action.
"""

from __future__ import annotations

from datetime import timedelta
from time import perf_counter
from typing import Callable

from api.graph.events import emit_step, emit_tool
from api.graph.state import TurnState, is_fresh, utcnow

TOOL_LABELS = {
    "verify_identity": "account check",
    "get_subscription": "plan lookup",
    "get_contract": "contract lookup",
    "execute_action": "the change",
}


def run_tools(
    state: TurnState,
    *,
    calls: dict[str, Callable[..., dict]],
    tool_ttl: timedelta,
    now=utcnow,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    session = state["session"]
    ran = list(state.get("tools_this_turn") or [])
    escalation_reason = state.get("escalation_reason")
    failed_tool = state.get("failed_tool")
    block_reason = state.get("block_reason")

    while escalation_reason is None:
        if cancelled and cancelled():
            return _pack(session, ran, escalation_reason, failed_tool, block_reason, cancelled=True)
        name = _next_tool(state, session, ran)
        if name is None:
            break
        if _skippable(name, state, session, now(), tool_ttl):
            emit_step(name, "skipped")
            ran.append(name)
            continue
        session, status = _invoke(name, state, session, calls[name], now)
        ran.append(name)
        if status == "transport_failed" or (name == "execute_action" and status == "failed"):
            escalation_reason = "tool_unavailable"
            failed_tool = TOOL_LABELS[name]
            break
        if name == "execute_action" and status == "rejected":
            latest = (session.get("tool_results") or [])[-1]["result"]
            block_reason = latest.get("reason") or "That action was rejected."
            break
        if name == "verify_identity" and session.get("identity_status") != "verified":
            if _wrong_secret_count(session) >= 2:
                session = {**session, "identity_status": "failed"}
                escalation_reason = "identity_failed"
            break
    if escalation_reason is None and block_reason is None:
        block_reason = _block_reason(state, session, ran)
    return _pack(session, ran, escalation_reason, failed_tool, block_reason, cancelled=False)


def _next_tool(state: TurnState, session: dict, ran: list[str]) -> str | None:
    done = set(ran)
    if state.get("needs_account"):
        if "verify_identity" not in done:
            return "verify_identity"
        if session.get("identity_status") != "verified":
            return None
        if "get_subscription" not in done:
            return "get_subscription"
        if "get_contract" not in done:
            return "get_contract"
    # The proposal turn never reaches this. `confirmed` is only set on a later yes.
    if state.get("confirmed") and state.get("action") and "execute_action" not in done:
        if _action_allowed(state, session):
            return "execute_action"
    return None


def _skippable(name: str, state: TurnState, session: dict, now, tool_ttl: timedelta) -> bool:
    if name == "execute_action":
        return False
    if name == "verify_identity":
        if session.get("identity_status") != "verified":
            return False
        claimed = (state.get("claimed_email") or "").lower()
        previous = _verified_email(session)
        if claimed and previous and claimed != previous.lower():
            return False
        return is_fresh(session, name, now, tool_ttl)
    return is_fresh(session, name, now, tool_ttl)


def _invoke(name: str, state: TurnState, session: dict, fn: Callable[..., dict], now) -> tuple[dict, str]:
    args = _args(name, state, session)
    emit_step(name, "started")
    started = perf_counter()
    try:
        result = fn(**args)
    except Exception:
        try:
            result = fn(**args)
        except Exception:
            latency = _latency(started)
            emit_tool(name, "failed", latency)
            emit_step(name, "failed")
            session = _record(session, name, _public_args(name, args), {"error": "unavailable"}, "failed", latency, now, transport_error=True)
            return session, "transport_failed"
    if name == "execute_action" and result.get("status") == "failed" and result.get("retryable"):
        try:
            result = fn(**args)
        except Exception:
            result = {"status": "failed", "retryable": False}
    latency = _latency(started)
    status = _status(name, result)
    emit_tool(name, status, latency)
    emit_step(name, "completed" if status in {"succeeded", "rejected"} else "failed")
    public = _public_result(name, result)
    recorded = "failed" if status == "failed" else "succeeded" if status == "succeeded" else status
    session = _record(session, name, _public_args(name, args), public, recorded, latency, now)
    session = _apply(session, name, result)
    return session, status


def _args(name: str, state: TurnState, session: dict) -> dict:
    if name == "verify_identity":
        return {
            "session_id": session["session_id"],
            "claimed_email": state.get("claimed_email"),
            "verification_secret": state.get("claimed_secret"),
        }
    if name in {"get_subscription", "get_contract"}:
        return {"customer_id": session.get("customer_id")}
    pending = session.get("pending_action") or {}
    return {
        "customer_id": session.get("customer_id"),
        "action": state.get("action"),
        "params": dict(state.get("params") or {}),
        "idempotency_key": pending.get("idempotency_key"),
    }


def _apply(session: dict, name: str, result: dict) -> dict:
    if name == "verify_identity":
        if result.get("verified"):
            return {
                **session,
                "customer_id": result.get("customer_id"),
                "identity_status": "verified",
            }
        return {**session, "identity_status": "unverified"}
    if name == "get_subscription":
        return {**session, "subscription_tier": result.get("tier")}
    if name == "get_contract":
        return {**session, "contract_status": result.get("status")}
    if name == "execute_action" and result.get("status") == "completed":
        stale = []
        for record in session.get("tool_results") or []:
            if record.get("name") in {"get_subscription", "get_contract"}:
                stale.append({**record, "stale": True})
            else:
                stale.append(record)
        return {**session, "tool_results": stale, "pending_action": None}
    if name == "execute_action" and result.get("status") == "rejected":
        return {**session, "pending_action": None}
    return session


def _record(session: dict, name: str, args: dict, result: dict, status: str, latency_ms: int, now, transport_error: bool = False) -> dict:
    record = {
        "name": name,
        "args": args,
        "result": result,
        "status": status,
        "latency_ms": latency_ms,
        "created_at": now().isoformat(),
    }
    if transport_error:
        record["transport_error"] = True
    return {**session, "tool_results": [*(session.get("tool_results") or []), record]}


def _status(name: str, result: dict) -> str:
    if name == "verify_identity":
        return "succeeded" if result.get("verified") else "failed"
    if name == "execute_action":
        value = result.get("status")
        if value == "completed":
            return "succeeded"
        if value == "rejected":
            return "rejected"
        return "failed"
    return "succeeded"


def _public_args(name: str, args: dict) -> dict:
    if name != "verify_identity":
        return args
    return {"session_id": args.get("session_id"), "claimed_email": args.get("claimed_email"), "verification_secret": "[redacted]"}


def _public_result(name: str, result: dict) -> dict:
    if name == "verify_identity":
        if result.get("verified"):
            return {"verified": True, "customer_id": result.get("customer_id"), "display_name": result.get("display_name")}
        return {"verified": False, "reason": "not confirmed"}
    return dict(result)


def _action_allowed(state: TurnState, session: dict) -> bool:
    action = state.get("action")
    tier = session.get("subscription_tier")
    contract = session.get("contract_status")
    if session.get("identity_status") != "verified":
        return False
    if action == "send_password_reset":
        return True
    if action == "resend_invoice":
        return tier in {"pro", "enterprise"} and contract == "active" and bool((state.get("params") or {}).get("invoice_id"))
    if action == "update_seat_count":
        return tier == "enterprise" and contract == "active" and (state.get("params") or {}).get("seats") is not None
    return False


def _block_reason(state: TurnState, session: dict, ran: list[str]) -> str | None:
    action = state.get("action")
    if not action or session.get("identity_status") != "verified":
        return None
    if "get_contract" not in ran or "get_subscription" not in ran:
        return None
    if _action_allowed(state, session):
        return None
    contract = session.get("contract_status")
    tier = session.get("subscription_tier") or "account"
    if action != "send_password_reset" and contract in {"past_due", "cancelled"}:
        return f"Billing must be current before that change. The contract status is {contract}."
    if action == "update_seat_count":
        return f"Seat changes are not available on the {tier} plan."
    if action == "resend_invoice":
        return f"Invoice resend is not available on the {tier} plan."
    return "That action is not available on this account."


def _wrong_secret_count(session: dict) -> int:
    count = 0
    for record in session.get("tool_results") or []:
        if record.get("name") != "verify_identity":
            continue
        if record.get("status") == "succeeded":
            count = 0
        elif record.get("status") == "failed" and not record.get("transport_error"):
            count += 1
    return count


def _verified_email(session: dict) -> str | None:
    for record in reversed(session.get("tool_results") or []):
        if record.get("name") == "verify_identity" and record.get("status") == "succeeded":
            return (record.get("args") or {}).get("claimed_email")
    return None


def _latency(started: float) -> int:
    return int((perf_counter() - started) * 1000)


def _pack(session, ran, escalation_reason, failed_tool, block_reason, *, cancelled: bool) -> dict:
    return {
        "session": session,
        "tools_this_turn": ran,
        "escalation_reason": escalation_reason,
        "failed_tool": failed_tool,
        "block_reason": block_reason,
        "cancelled": cancelled,
    }
