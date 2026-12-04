"""LangGraph turn loop.

router -> tools | rag | escalate | respond
tools  -> rag | escalate | respond
rag    -> escalate | respond
escalate -> respond -> end

Tools and retrieval are injected. The graph decides when they run.
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import Callable, Iterator

from langgraph.graph import END, START, StateGraph

from api.graph.escalate import run_escalation
from api.graph.events import bind_emitter, emit, reset_emitter
from api.graph.executor import run_tools
from api.graph.reply import FALLBACK_REPLY, run_reply
from api.graph.retrieve import run_retrieval
from api.graph.state import TurnState, append_message, start_state, utcnow
from api.graph.understand import router

_END = object()


@dataclass
class TurnDeps:
    """Callables the loop already expects to exist. Tests pass fakes. Live wiring passes the real tools."""

    verify_identity: Callable[..., dict]
    get_subscription: Callable[..., dict]
    get_contract: Callable[..., dict]
    execute_action: Callable[..., dict]
    retrieve: Callable[..., object]
    get_tier_docs: Callable[..., dict] | None = None
    tool_ttl: timedelta = timedelta(minutes=15)
    now: Callable = utcnow
    cancelled: Callable[[], bool] | None = None

    def calls(self) -> dict[str, Callable[..., dict]]:
        return {
            "verify_identity": self.verify_identity,
            "get_subscription": self.get_subscription,
            "get_contract": self.get_contract,
            "execute_action": self.execute_action,
        }


class TurnStream:
    """Events yielded as the nodes emit them. `session` and `reply` are set once iteration finishes."""

    def __init__(self, session: dict, text: str, *, turn_id: str, channel: str, deps: TurnDeps) -> None:
        self.session = session
        self.reply = ""
        self._queue: queue.Queue = queue.Queue()
        self._thread = threading.Thread(
            target=self._run,
            args=(session, text, turn_id, channel, deps),
            daemon=True,
        )
        self._thread.start()

    def __iter__(self) -> Iterator[dict]:
        try:
            while True:
                item = self._queue.get()
                if item is _END:
                    return
                yield item
        finally:
            self._thread.join(timeout=5)

    def _run(self, session: dict, text: str, turn_id: str, channel: str, deps: TurnDeps) -> None:
        token = bind_emitter(self._queue.put)
        try:
            graph = compile_graph(deps)
            final = graph.invoke(start_state(session, text, turn_id=turn_id, channel=channel))
            self.session = final["session"]
            self.reply = final.get("reply") or ""
            emit({"type": "done", "turn_id": turn_id, "interrupted": bool(final.get("cancelled"))})
        except Exception:
            self.reply = FALLBACK_REPLY
            self.session = append_message(
                start_state(session, text, turn_id=turn_id, channel=channel)["session"],
                role="user",
                content=text.strip(),
                channel=channel,
            )
            self.session = append_message(self.session, role="assistant", content=FALLBACK_REPLY, channel=channel)
            emit({"type": "error", "type_name": "graph_error", "message": FALLBACK_REPLY})
            emit({"type": "token", "text": FALLBACK_REPLY})
            emit({"type": "done", "turn_id": turn_id, "interrupted": False})
        finally:
            reset_emitter(token)
            self._queue.put(_END)


def run_agent(session: dict, text: str, *, turn_id: str, channel: str = "chat", deps: TurnDeps | None = None) -> TurnStream:
    """Run one turn with the mock tools and the RAG gate.

    verify_user, get_subscription, get_contract, and execute_action are the account tools.
    get_tier_docs loads tier passages. retrieve_grounded applies the confidence gate.
    """
    return stream_turn(session, text, turn_id=turn_id, channel=channel, deps=deps or default_agent_deps())


def default_agent_deps() -> TurnDeps:
    import os

    from api.rag.offline import offline_retrieve
    from api.tools import execute_action, get_contract, get_subscription, get_tier_docs, verify_user

    def retrieve(question: str, *, tier: str | None = None, contract_status: str | None = None):
        if os.environ.get("OPENAI_API_KEY", "").strip():
            from api.rag import retrieve_grounded

            return retrieve_grounded(question, tier=tier, contract_status=contract_status)
        return offline_retrieve(question, tier=tier, contract_status=contract_status)

    return TurnDeps(
        verify_identity=verify_user,
        get_subscription=get_subscription,
        get_contract=get_contract,
        execute_action=execute_action,
        retrieve=retrieve,
        get_tier_docs=get_tier_docs,
    )


def stream_turn(session: dict, text: str, *, turn_id: str, channel: str = "chat", deps: TurnDeps) -> TurnStream:
    """Run one turn. The caller saves `stream.session` after consuming the events."""
    return TurnStream(session, text, turn_id=turn_id, channel=channel, deps=deps)


def compile_graph(deps: TurnDeps):
    def route_node(state: TurnState) -> dict:
        return router(state, tool_ttl=deps.tool_ttl, now=deps.now)

    def tools_node(state: TurnState) -> dict:
        return run_tools(state, calls=deps.calls(), tool_ttl=deps.tool_ttl, now=deps.now, cancelled=deps.cancelled)

    def rag_node(state: TurnState) -> dict:
        if deps.cancelled and deps.cancelled():
            return {"cancelled": True}
        update = run_retrieval(state, deps.retrieve, get_tier_docs=deps.get_tier_docs)
        if deps.cancelled and deps.cancelled():
            return {**update, "cancelled": True, "escalation_reason": None}
        return update

    builder = StateGraph(TurnState)
    builder.add_node("router", route_node)
    builder.add_node("tools", tools_node)
    builder.add_node("rag", rag_node)
    builder.add_node("escalate", run_escalation)
    builder.add_node("respond", run_reply)
    builder.add_edge(START, "router")
    builder.add_conditional_edges("router", route_after_router, ["tools", "rag", "escalate", "respond"])
    builder.add_conditional_edges("tools", route_after_tools, ["rag", "escalate", "respond"])
    builder.add_conditional_edges("rag", route_after_rag, ["escalate", "respond"])
    builder.add_edge("escalate", "respond")
    builder.add_edge("respond", END)
    return builder.compile()


def route_after_router(state: TurnState) -> str:
    if state.get("escalation_reason"):
        return "escalate"
    if state.get("route") == "clarify":
        return "respond"
    if state.get("route") == "faq":
        return "rag"
    return "tools"


def route_after_tools(state: TurnState) -> str:
    if state.get("cancelled"):
        return "respond"
    if state.get("escalation_reason"):
        return "escalate"
    if state.get("needs_account") and state["session"].get("identity_status") != "verified":
        return "respond"
    if state.get("needs_policy"):
        return "rag"
    return "respond"


def route_after_rag(state: TurnState) -> str:
    if state.get("cancelled"):
        return "respond"
    if state.get("escalation_reason"):
        return "escalate"
    return "respond"
