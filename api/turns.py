"""Session event bus, trace assembly, and the guarded turn runner.

POST /turns starts the graph on a background thread and publishes each event.
GET /events replays anything already published, then follows the live queue.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from api.faults import RATE_LIMIT_MESSAGE, TIMEOUT_RETRY_MESSAGE, simulated_fault
from api.graph import TurnDeps, stream_turn
from api.graph.reply import FALLBACK_REPLY
from api.graph.state import append_message, parse_time, utcnow
from api.rag.chunk import token_count
from api.rag.offline import offline_retrieve
from api.session import SessionStore
from api.tools import execute_action, get_contract, get_subscription, get_tier_docs, verify_user

_HISTORY_LIMIT = 500


class EventBus:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._history: dict[str, list[dict]] = {}
        self._subscribers: dict[str, list[queue.Queue]] = {}

    def publish(self, session_id: str, event: dict) -> None:
        with self._lock:
            history = self._history.setdefault(session_id, [])
            history.append(event)
            if len(history) > _HISTORY_LIMIT:
                del history[: len(history) - _HISTORY_LIMIT]
            subscribers = list(self._subscribers.get(session_id, []))
        for subscriber in subscribers:
            subscriber.put(event)

    def subscribe(self, session_id: str) -> tuple[queue.Queue, list[dict]]:
        subscriber: queue.Queue = queue.Queue()
        with self._lock:
            backlog = list(self._history.get(session_id, []))
            self._subscribers.setdefault(session_id, []).append(subscriber)
        return subscriber, backlog

    def unsubscribe(self, session_id: str, subscriber: queue.Queue) -> None:
        with self._lock:
            subscribers = self._subscribers.get(session_id, [])
            if subscriber in subscribers:
                subscribers.remove(subscriber)


class TraceBuilder:
    """Fold step and tool events into the drawer trace.

    The trace carries step latency, tool results, the retrieval record, token
    counts, an estimated cost, the rolling summary, and any error. The
    assistant message the customer reads does not include those fields.
    """

    def __init__(self, *, session_id: str, turn_id: str, channel: str) -> None:
        self.trace_id = str(uuid.uuid4())
        self.session_id = session_id
        self.turn_id = turn_id
        self.channel = channel
        self.steps: list[dict] = []
        self.tools: list[dict] = []
        self.retrieval: dict | None = None
        self.error: dict | None = None
        self._open: dict[str, dict] = {}

    def observe(self, event: dict) -> None:
        kind = event.get("type")
        now = datetime.now(timezone.utc).isoformat()
        if kind == "step":
            name = event["name"]
            status = event["status"]
            if status == "started":
                self._open[name] = {"name": name, "started_at": now, "status": "started"}
                return
            started = self._open.pop(name, {"name": name, "started_at": now})
            started_at = _parse(started["started_at"])
            latency_ms = 0 if status == "skipped" else int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000)
            self.steps.append({
                "name": name,
                "started_at": started["started_at"],
                "ended_at": now,
                "status": status,
                "latency_ms": latency_ms,
            })
        elif kind == "tool":
            self.tools.append({
                "name": event["name"],
                "status": event["status"],
                "latency_ms": event.get("latency_ms"),
            })
        elif kind == "error":
            self.error = {
                "type": event.get("type_name") or event.get("error_type") or "error",
                "retry_count": event.get("retry_count", 0),
            }

    def finish(self, session: dict, reply: str, user_text: str) -> dict:
        retrievals = session.get("retrievals") or []
        retrieval = retrievals[-1] if retrievals else None
        input_tokens = token_count(user_text) + token_count(session.get("summary") or "")
        output_tokens = token_count(reply)
        model = os.environ.get("CHAT_MODEL", "").strip() or "template"
        return {
            "trace_id": self.trace_id,
            "session_id": self.session_id,
            "turn_id": self.turn_id,
            "channel": self.channel,
            "steps": self.steps,
            "retrieval": retrieval,
            "tools": self.tools,
            "usage": {"input_tokens": input_tokens, "output_tokens": output_tokens, "model": model},
            "cost_usd": _estimate_cost(input_tokens, output_tokens),
            "cost_label": "estimate",
            "summary": session.get("summary") or "",
            "error": self.error,
        }


class TurnService:
    def __init__(self, store: SessionStore, deps_factory: Callable[[str | None, Callable[[], bool]], TurnDeps] | None = None) -> None:
        self.store = store
        self.bus = EventBus()
        self._deps_factory = deps_factory or default_deps
        self._active: dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def start(self, session_id: str, text: str, channel: str, fault: str | None) -> str:
        session = self.store.get(session_id)
        if session is None:
            raise KeyError(session_id)
        turn_id = str(uuid.uuid4())
        cancel = threading.Event()
        with self._lock:
            if session_id in self._active:
                raise RuntimeError("turn already running")
            self._active[session_id] = cancel
        threading.Thread(
            target=self._run,
            args=(session, text, channel, turn_id, fault, cancel),
            daemon=True,
        ).start()
        return turn_id

    def interrupt(self, session_id: str) -> bool:
        if self.store.get(session_id) is None:
            raise KeyError(session_id)
        with self._lock:
            cancel = self._active.get(session_id)
        if cancel is None:
            return False
        cancel.set()
        return True

    def _run(self, session: dict, text: str, channel: str, turn_id: str, fault: str | None, cancel: threading.Event) -> None:
        session_id = session["session_id"]
        try:
            if fault == "llm_timeout":
                self._fail_model(session, text, channel, turn_id, "llm_timeout", TIMEOUT_RETRY_MESSAGE, attempts=2)
                return
            if fault == "rate_limit":
                self._fail_model(session, text, channel, turn_id, "rate_limit", RATE_LIMIT_MESSAGE, attempts=3, backoff=True)
                return
            was_idle = _is_idle(session)
            deps = self._deps_factory(fault, cancel.is_set)
            stream = stream_turn(session, text, turn_id=turn_id, channel=channel, deps=deps)
            builder = TraceBuilder(session_id=session_id, turn_id=turn_id, channel=channel)
            for event in stream:
                if event.get("type") == "done":
                    self._finish(stream.session, stream.reply, text, channel, turn_id, builder, was_idle, event)
                    return
                if event.get("type") == "token" and was_idle:
                    event = {**event, "text": f"Welcome back. {event.get('text', '')}"}
                builder.observe(event)
                self.bus.publish(session_id, envelope(event))
            self._finish(stream.session, stream.reply, text, channel, turn_id, builder, was_idle, {"type": "done", "turn_id": turn_id, "interrupted": False})
        except Exception:
            failed = _with_fallback(session, text, channel, FALLBACK_REPLY)
            self.store.save(failed)
            self.bus.publish(session_id, envelope({"type": "error", "error_type": "graph_error", "message": FALLBACK_REPLY, "retry_count": 0}))
            self.bus.publish(session_id, envelope({"type": "token", "text": FALLBACK_REPLY}))
            self.bus.publish(session_id, envelope({"type": "done", "turn_id": turn_id, "interrupted": False}))
        finally:
            with self._lock:
                self._active.pop(session_id, None)

    def _fail_model(self, session: dict, text: str, channel: str, turn_id: str, error_type: str, message: str, *, attempts: int, backoff: bool = False) -> None:
        session_id = session["session_id"]
        if error_type == "llm_timeout" and attempts > 1:
            self.bus.publish(session_id, envelope({"type": "error", "error_type": error_type, "message": TIMEOUT_RETRY_MESSAGE, "retry_count": 1}))
        for attempt in range(1, attempts):
            if backoff:
                time.sleep(min(0.01 * (2 ** (attempt - 1)), 0.05))
        saved = _with_fallback(session, text, channel, message if error_type == "rate_limit" else FALLBACK_REPLY)
        reply = message if error_type == "rate_limit" else FALLBACK_REPLY
        builder = TraceBuilder(session_id=session_id, turn_id=turn_id, channel=channel)
        builder.observe({"type": "error", "error_type": error_type, "retry_count": attempts - 1})
        trace = builder.finish(saved, reply, text)
        self.store.save(saved)
        self.store.save_trace(trace)
        offer = {"offer": "specialist"} if error_type == "rate_limit" else {}
        self.bus.publish(session_id, envelope({"type": "error", "error_type": error_type, "message": reply, "retry_count": attempts - 1, **offer}))
        self.bus.publish(session_id, envelope({"type": "token", "text": reply}))
        self.bus.publish(session_id, {"event": "trace", "data": trace})
        self.bus.publish(session_id, envelope({"type": "done", "turn_id": turn_id, "interrupted": False}))

    def _finish(self, session: dict, reply: str, text: str, channel: str, turn_id: str, builder: TraceBuilder, was_idle: bool, done: dict) -> None:
        if was_idle and session.get("messages"):
            messages = [dict(message) for message in session["messages"]]
            if messages and messages[-1]["role"] == "assistant":
                messages[-1]["content"] = f"Welcome back. {messages[-1]['content']}"
                session = {**session, "messages": messages}
                reply = messages[-1]["content"]
        self.store.save(session)
        trace = builder.finish(session, reply, text)
        self.store.save_trace(trace)
        self.bus.publish(session["session_id"], {"event": "trace", "data": trace})
        self.bus.publish(session["session_id"], envelope(done))


def default_deps(fault: str | None, cancelled: Callable[[], bool]) -> TurnDeps:
    minutes = float(os.environ.get("TOOL_TTL_MINUTES", "15") or 15)

    def contract(*, customer_id: str) -> dict:
        if fault == "tool:get_contract":
            raise TimeoutError("contract tool timed out")
        return get_contract(customer_id=customer_id)

    def action(*, customer_id: str, action: str, params: dict, idempotency_key: str | None) -> dict:
        if fault == "tool:execute_action":
            return {"status": "failed", "retryable": True}
        return execute_action(customer_id=customer_id, action=action, params=params, idempotency_key=idempotency_key)

    retrieve = live_retrieve if os.environ.get("OPENAI_API_KEY", "").strip() else offline_retrieve
    return TurnDeps(
        verify_identity=verify_user,
        get_subscription=get_subscription,
        get_contract=contract,
        execute_action=action,
        retrieve=retrieve,
        get_tier_docs=get_tier_docs,
        tool_ttl=timedelta(minutes=minutes),
        cancelled=cancelled,
    )


def live_retrieve(question: str, *, tier: str | None = None, contract_status: str | None = None):
    from api.rag.gate import retrieve_grounded

    return retrieve_grounded(question, tier=tier, contract_status=contract_status)


def envelope(event: dict) -> dict:
    """Separate the SSE event name from the payload so `type` can mean the error kind."""
    kind, data = _split(event)
    return {"event": kind, "data": data}


def format_sse(event: dict) -> str:
    return f"event: {event['event']}\ndata: {json.dumps(event['data'])}\n\n"


def _split(event: dict) -> tuple[str, dict]:
    kind = str(event.get("type") or "message")
    data = {key: value for key, value in event.items() if key != "type"}
    if kind == "error":
        data["type"] = data.pop("error_type", None) or data.pop("type_name", None) or "error"
    return kind, data


def _with_fallback(session: dict, text: str, channel: str, reply: str) -> dict:
    """Keep identity, tools, and any pending action. A voice failure stays on the chat session."""
    current = session.get("channel")
    merged = channel if not session.get("messages") or current in {None, "", channel} else "mixed"
    updated = append_message(session, role="user", content=text.strip(), channel=channel)
    updated = append_message(updated, role="assistant", content=reply, channel=channel)
    return {**updated, "channel": merged, "last_message_at": utcnow().isoformat(), "active_turn_id": None}


def _is_idle(session: dict) -> bool:
    stamp = session.get("last_message_at")
    if not stamp or not session.get("messages"):
        return False
    minutes = float(os.environ.get("IDLE_RESET_MINUTES", "30") or 30)
    return utcnow() - parse_time(stamp) > timedelta(minutes=minutes)


def _estimate_cost(input_tokens: int, output_tokens: int) -> float | None:
    raw_in = os.environ.get("PRICE_IN", "").strip()
    raw_out = os.environ.get("PRICE_OUT", "").strip()
    if not raw_in or not raw_out:
        return None
    return (input_tokens * float(raw_in) + output_tokens * float(raw_out)) / 1_000_000


def _parse(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def fault_from_header(header: str | None) -> str | None:
    return simulated_fault(header)
