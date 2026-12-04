"""Fixture accounts for the worked turns. Results follow the tool contracts in AGENT.md.

A repeated execute_action key returns the original confirmation code.
"""

from __future__ import annotations

import hashlib
import threading

from api.tools.failures import check

_LOCK = threading.Lock()
_COMPLETED: dict[str, dict] = {}

CUSTOMERS = {
    "ava@northstar.example": {
        "secret": "4242",
        "customer_id": "cus_ava",
        "display_name": "Ava",
        "tier": "pro",
        "renews_on": "2026-03-01",
        "seats": 5,
        "status": "active",
        "plan_name": "Pro",
        "ends_on": "2027-03-01",
    },
    "leo@northstar.example": {
        "secret": "1881",
        "customer_id": "cus_leo",
        "display_name": "Leo",
        "tier": "enterprise",
        "renews_on": "2026-06-01",
        "seats": 40,
        "status": "active",
        "plan_name": "Enterprise",
        "ends_on": "2027-06-01",
    },
    "mia@northstar.example": {
        "secret": "9000",
        "customer_id": "cus_mia",
        "display_name": "Mia",
        "tier": "pro",
        "renews_on": "2026-02-01",
        "seats": 5,
        "status": "past_due",
        "plan_name": "Pro",
        "ends_on": "2026-02-01",
    },
}

_BY_ID = {row["customer_id"]: row for row in CUSTOMERS.values()}


def verify_identity(
    *,
    session_id: str,
    claimed_email: str | None = None,
    claimed_customer_id: str | None = None,
    verification_secret: str | None = None,
    simulate: str | None = None,
) -> dict:
    """Confirm the caller. Accepts an email or a customer id plus the secret.

    session_id is part of the contract. The secret is never copied into the result.
    """
    del session_id
    forced = check(simulate)
    if forced is not None:
        return {"verified": False, "reason": "not confirmed"}
    row = _customer(claimed_email, claimed_customer_id)
    if row is None or row["secret"] != (verification_secret or ""):
        return {"verified": False, "reason": "not confirmed"}
    return {"verified": True, "customer_id": row["customer_id"], "display_name": row["display_name"]}


def get_subscription(*, customer_id: str, simulate: str | None = None) -> dict:
    forced = check(simulate)
    if forced is not None:
        return forced
    row = _require(customer_id)
    return {"tier": row["tier"], "renews_on": row["renews_on"], "seats": row["seats"]}


def get_contract(*, customer_id: str, simulate: str | None = None) -> dict:
    forced = check(simulate)
    if forced is not None:
        return forced
    row = _require(customer_id)
    return {"status": row["status"], "plan_name": row["plan_name"], "ends_on": row["ends_on"]}


def execute_action(
    *,
    customer_id: str,
    action: str,
    params: dict,
    idempotency_key: str | None,
    simulate: str | None = None,
) -> dict:
    forced = check(simulate)
    if forced is not None:
        return forced
    key = idempotency_key or f"{customer_id}:{action}"
    with _LOCK:
        previous = _COMPLETED.get(key)
        if previous is not None:
            return dict(previous)
        result = _perform(customer_id, action, params or {}, key)
        if result.get("status") == "completed":
            _COMPLETED[key] = dict(result)
        return result


def _perform(customer_id: str, action: str, params: dict, key: str) -> dict:
    row = _require(customer_id)
    if action == "send_password_reset":
        return _done(key, "The password reset was sent.")
    if action == "resend_invoice":
        if row["tier"] not in {"pro", "enterprise"} or row["status"] != "active":
            return {"status": "rejected", "reason": "Invoice resend is not available on this account."}
        if not params.get("invoice_id"):
            return {"status": "rejected", "reason": "An invoice id is required."}
        return _done(key, "The invoice was resent.")
    if action == "update_seat_count":
        if row["tier"] != "enterprise" or row["status"] != "active":
            return {"status": "rejected", "reason": "Seat changes are not available on this account."}
        if params.get("seats") is None:
            return {"status": "rejected", "reason": "A seat count is required."}
        return _done(key, "The seat count was updated.")
    return {"status": "rejected", "reason": "That action is not available."}


def _done(key: str, summary: str) -> dict:
    code = "NC-" + hashlib.sha256(key.encode()).hexdigest()[:6].upper()
    return {"status": "completed", "confirmation_code": code, "summary": summary}


def _customer(claimed_email: str | None, claimed_customer_id: str | None) -> dict | None:
    if claimed_email:
        return CUSTOMERS.get(claimed_email.lower())
    if claimed_customer_id:
        return _BY_ID.get(claimed_customer_id)
    return None


def _require(customer_id: str) -> dict:
    row = _BY_ID.get(customer_id)
    if row is None:
        raise KeyError(customer_id)
    return row
