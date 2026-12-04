# Decisions

Accepted choices for this assignment. `ARCHITECTURE.md` describes the system these choices produce. `AGENT.md` is unchanged by a stack choice: the turn loop, tools, and gate stay the same if a decision below is revised.

Status values: **Accepted**, **Superseded**. When a choice changes, add a new entry and mark the old one superseded. Do not rewrite history.

## ADR-001 — FastAPI and LangGraph as the agent runtime

**Status:** Accepted

The assignment allows FastAPI or Node, and LangGraph, Mastra, or a custom state machine. The turn loop is a fixed graph with skips, a one-time retrieval retry, and a hard stop before unconfirmed writes. LangGraph models that graph directly. FastAPI is the Python host that can hold an SSE connection open and cancel an in-flight graph task on barge-in.

**Consequences:** The API is Python. The Next.js app stays a client. Two processes, two deploy targets.

**Alternatives:** A Node server with Mastra would collapse the stack to one language. A hand-rolled state machine would remove a dependency and would still satisfy the assignment. Pick either only if LangGraph gets in the way of streaming or cancellation.

## ADR-002 — Next.js App Router for the client

**Status:** Accepted

The assignment requires a React/Next.js chat UI, live step updates, a voice toggle, waveforms, transcripts, interruption, and a collapsible drawer. The App Router app owns presentation only. It posts text and renders SSE events.

**Consequences:** No policy logic in client components. A step label in the transcript comes from the server.

## ADR-003 — SSE for agent output, text for voice input

**Status:** Accepted

Chat and voice both submit a user turn as text and consume the same SSE event stream. Voice input is the browser speech recognizer. TTS is a separate audio stream the client aborts on barge-in. The microphone waveform and the playback waveform come from `AnalyserNode`.

The turn loop receives text either way, so chat and voice cannot drift into two policies.

**Consequences:** Voice depends on a browser with the Web Speech API, which is acceptable for the Loom in Chrome. Raw audio is not uploaded, transcribed server-side, or stored.

**Alternatives:** A WebSocket that carries partial audio is the right follow-on if the demo must run in browsers without Web Speech. SSE still fits server-to-client events in that design.

## ADR-004 — Postgres with pgvector for sessions, passages, and traces

**Status:** Accepted

Sessions have to survive a channel switch and a refresh. Passages need a metadata filter on tier plus cosine search. Traces need to be queryable for the drawer. One Postgres database covers all three. Neon (or any managed Postgres with pgvector) is the hosted instance. Local development uses Docker.

**Consequences:** The API host must be able to hold pool connections. Embeddings are 1536-d by default. Moving the vector index to Pinecone or Qdrant later means leaving session and trace tables where they are.

**Alternatives:** Pinecone or Qdrant are allowed by the assignment and are faster to stand up if pgvector hosting slips. They do not remove the need for a session store.

## ADR-005 — Heading-aware chunks, then a score gate

**Status:** Accepted

Support policy is a set of short rules, not a book. Chunks follow `##` headings, split again only past 500 tokens, with an 80-token overlap, and carry `tier`, `title`, `heading`, and `source_url`.

Retrieval filters by the verified tier, takes four neighbors, and accepts the context only when cosine similarity is at least 0.72, a second check confirms the passage answers the question, and the top two passages do not contradict. One query rewrite is allowed. Failure escalates.

**Consequences:** 0.72 must be calibrated on this corpus before the demo. A different embedding model requires re-calibration. The second check costs one extra model call on policy turns.

**Alternatives:** A single LLM-as-judge with no score threshold hides retrieval failures inside a prompt. Fixed-size chunks ignore article structure and split rules in half.

## ADR-006 — Confirm, then act, with an idempotency key

**Status:** Accepted

`execute_action` runs on the turn after the customer agrees, never on the turn that proposes the action. The key is `session_id + action + turn_id`. A retry returns the same confirmation code. `past_due` and `cancelled` contracts reject writes in the tool, not only in the prompt.

**Consequences:** The graph has a `pending_action` state. The demo script must show the confirmation as its own turn.

## ADR-007 — Mock tools in-process, with a fault header

**Status:** Accepted

The five tools are Python functions over a fixture file. Their response schemas match `AGENT.md`. The model has no tool beyond that list.

`X-Simulate-Failure` forces `llm_timeout`, `rate_limit`, or a named tool failure when `ENABLE_FAULTS` is set. The Loom can show resilience without waiting for a real outage.

**Consequences:** Fixtures include one pro active account, one enterprise active account, and one pro past-due account. Those identities are the demo script.

## ADR-008 — Traces are a side channel

**Status:** Accepted

Prompts, scores, token counts, latency, and estimated cost travel in the `trace` SSE event and the trace table. They are not appended to the assistant message. Cost uses env prices and is labeled as an estimate in the drawer.

**Consequences:** The drawer can be wrong only if the trace writer is wrong. Customer copy stays free of internal fields.

## ADR-009 — Split deploy

**Status:** Accepted

The Next.js app deploys to Vercel. FastAPI deploys to a long-lived host because SSE, TTS, and graph cancellation outlive a typical serverless limit. Managed Postgres holds the data.

**Consequences:** `NEXT_PUBLIC_API_BASE_URL` points at the API host. CORS allows the Vercel origin. Two logs to check during the demo.

## ADR-010 — Scope that stays out of this submission

**Status:** Accepted

This submission does not include real authentication, real billing, a human agent console, persisted call audio, or multi-language support. Escalation stores a handoff packet and shows it. It does not page a person.

Identity is the mock secret on the fixture. That is enough to demonstrate the gate. It is not an auth design.

## Open points

Resolve these during the build. Record the outcome as a new ADR.

| Point | Default if still open at demo time |
| --- | --- |
| Chat model name | Whatever `CHAT_MODEL` points at, streaming, with a 12s timeout |
| Exact TTS provider | The provider that can stream and be aborted, behind `TTS_MODEL` |
| Cosine bar after calibration | Keep 0.72 unless the worked turns fail, then record the new value here and in `.env.example` |
