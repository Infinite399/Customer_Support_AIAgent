"""Live progress events. Nodes emit here. The SSE handler forwards the same dicts.

Customer-safe step labels are the only text that belongs in the transcript.
Tool payloads are for the drawer. The verification secret is never copied onto an event.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import Callable

Emitter = Callable[[dict], None]

_emitter: ContextVar[Emitter | None] = ContextVar("turn_emitter", default=None)

STEP_LABELS = {
    "verify_identity": "Checking your account",
    "get_subscription": "Looking up your plan",
    "get_contract": "Looking up your plan",
    "retrieve": "Searching the help center",
    "execute_action": "Preparing the change",
}


def bind_emitter(emitter: Emitter | None):
    return _emitter.set(emitter)


def reset_emitter(token) -> None:
    _emitter.reset(token)


def emit(event: dict) -> None:
    """Hand one event to the active turn. Also forward it on LangGraph's custom stream when one is open."""
    sink = _emitter.get()
    if sink is not None:
        sink(event)
    writer = _langgraph_writer()
    if writer is not None:
        writer(event)


def emit_step(name: str, status: str) -> None:
    emit({"type": "step", "name": name, "label": STEP_LABELS.get(name, name), "status": status})


def emit_tool(name: str, status: str, latency_ms: int | None, *, gate: str | None = None) -> None:
    event: dict = {"type": "tool", "name": name, "status": status, "latency_ms": latency_ms}
    if gate is not None:
        event["gate"] = gate
    emit(event)


def _langgraph_writer():
    try:
        from langgraph.config import get_stream_writer
    except Exception:
        return None
    try:
        return get_stream_writer()
    except Exception:
        return None
