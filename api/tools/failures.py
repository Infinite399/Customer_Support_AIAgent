"""Failure modes a caller can set on a mock tool. Unset means the fixture path.

timeout raises TimeoutError. unavailable and retryable return a failed tool result.
"""

from __future__ import annotations


def check(simulate: str | None) -> dict | None:
    if not simulate:
        return None
    if simulate == "timeout":
        raise TimeoutError("tool timed out")
    if simulate == "retryable":
        return {"status": "failed", "retryable": True}
    if simulate == "unavailable":
        return {"status": "failed", "retryable": False}
    raise ValueError(f"unknown failure mode: {simulate}")
