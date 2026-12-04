"""Demo fault injection for timeouts, rate limits, and tool failures.

X-Simulate-Failure is honored only when ENABLE_FAULTS is set.
"""

from __future__ import annotations

import os

ALLOWED = {"llm_timeout", "rate_limit", "tool:get_contract", "tool:execute_action"}

TIMEOUT_RETRY_MESSAGE = "This is taking longer than it should. Trying a shorter answer."
RATE_LIMIT_MESSAGE = "We're at capacity for a moment. I can retry, or hand this to a specialist."


def simulated_fault(header: str | None) -> str | None:
    if os.environ.get("ENABLE_FAULTS", "").strip() not in {"1", "true", "TRUE", "yes"}:
        return None
    if header not in ALLOWED:
        return None
    return header
