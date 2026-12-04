"""FastAPI app, server-sent events, and interrupt route.

POST /sessions/{id}/turns returns 202. GET /sessions/{id}/events is the SSE stream.
The browser opens the stream first, then posts the turn. Events are buffered until it connects.
"""

from __future__ import annotations

import os
import queue

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from api.session import SessionStore, store_from_env
from api.turns import TurnService, fault_from_header, format_sse


class TurnBody(BaseModel):
    text: str = Field(min_length=1)
    channel: str = "chat"


class SpeechBody(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


def create_app(store: SessionStore | None = None, deps_factory=None) -> FastAPI:
    session_store = store or store_from_env()
    service = TurnService(session_store, deps_factory)
    app = FastAPI(
        title="Northstar Support",
        telemetry={"tracing": False, "metrics": False, "logs": False},
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_origins(),
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

    @app.get("/")
    def root() -> dict[str, str]:
        return {"status": "ok", "health": "/health"}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/voice")
    def voice() -> dict[str, str]:
        """Browser speech is the demo path. OpenAI speech is used only when a TTS model and key are set."""
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        model = os.environ.get("TTS_MODEL", "").strip()
        return {"stt": "browser", "tts": "openai" if key and model else "browser"}

    @app.post("/tts")
    def tts(body: SpeechBody) -> Response:
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        model = os.environ.get("TTS_MODEL", "").strip()
        if not key or not model:
            raise HTTPException(status_code=501, detail="browser speech synthesis")
        from openai import OpenAI

        voice_name = os.environ.get("TTS_VOICE", "alloy").strip() or "alloy"
        audio = OpenAI(api_key=key).audio.speech.create(
            model=model,
            voice=voice_name,
            input=body.text,
            response_format="mp3",
        )
        payload = audio.read() if hasattr(audio, "read") else audio.content
        return Response(content=payload, media_type="audio/mpeg")

    @app.post("/sessions", status_code=201)
    def create_session() -> dict[str, str]:
        session = session_store.create()
        return {"session_id": session["session_id"]}

    @app.get("/sessions/{session_id}")
    def read_session(session_id: str) -> dict:
        session = session_store.get(session_id)
        if session is None:
            raise HTTPException(status_code=404, detail="session not found")
        return session

    @app.post("/sessions/{session_id}/turns", status_code=202)
    def create_turn(session_id: str, body: TurnBody, request: Request) -> dict[str, str]:
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=422, detail="text is required")
        if body.channel not in {"chat", "voice"}:
            raise HTTPException(status_code=422, detail="channel must be chat or voice")
        try:
            turn_id = service.start(session_id, text, body.channel, fault_from_header(request.headers.get("x-simulate-failure")))
        except KeyError:
            raise HTTPException(status_code=404, detail="session not found") from None
        except RuntimeError:
            raise HTTPException(status_code=409, detail="a turn is already running") from None
        return {"turn_id": turn_id}

    @app.get("/sessions/{session_id}/events")
    def session_events(session_id: str) -> StreamingResponse:
        if session_store.get(session_id) is None:
            raise HTTPException(status_code=404, detail="session not found")

        def generate():
            subscriber, backlog = service.bus.subscribe(session_id)
            try:
                for event in backlog:
                    yield format_sse(event)
                while True:
                    try:
                        event = subscriber.get(timeout=15)
                    except queue.Empty:
                        yield ": ping\n\n"
                        continue
                    yield format_sse(event)
            finally:
                service.bus.unsubscribe(session_id, subscriber)

        return StreamingResponse(
            generate(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/sessions/{session_id}/interrupt", status_code=202)
    def interrupt(session_id: str) -> dict[str, bool]:
        try:
            cancelled = service.interrupt(session_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="session not found") from None
        return {"cancelled": cancelled}

    return app


def _origins() -> list[str]:
    raw = os.environ.get("CORS_ORIGINS", "http://localhost:3000")
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


app = create_app()
