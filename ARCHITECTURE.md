# Architecture

How the Customer Support AI Agent is built. Behavior lives in `AGENT.md`. Choices and rejected options live in `DECISIONS.md`. Build order lives in `PLAN.md`.

Product defaults match `AGENT.md`: Northstar, a subscription product with free, pro, and enterprise tiers.

## What this system is

A Next.js client and a FastAPI agent runtime share one session. Chat and voice are two presentations of the same turn loop. The loop retrieves policy from pgvector, calls mock account tools, and streams steps, tokens, and a trace to the UI.

```mermaid
flowchart LR
  subgraph client [Next.js]
    Chat[Chat transcript]
    Voice[Voice toggle and waveform]
    Drawer[Observability drawer]
  end

  subgraph api [FastAPI]
    Turns[Turn API]
    Graph[LangGraph turn loop]
    Tools[Mock tools]
    Gate[Grounding gate]
  end

  DB[(Postgres + pgvector)]
  LLM[Streaming chat model]
  Embed[Embedding model]
  TTS[TTS]

  Chat -->|POST turn| Turns
  Voice -->|POST transcript or interrupt| Turns
  Turns --> Graph
  Graph --> Tools
  Graph --> Gate
  Gate --> DB
  Graph --> LLM
  Turns -->|SSE events| Chat
  Turns -->|SSE events| Drawer
  Turns --> TTS
  TTS -->|audio stream| Voice
  Turns --> DB
```

## Responsibilities

| Piece | Owns | Does not own |
| --- | --- | --- |
| `web/` | Transcript, composer, voice controls, waveform, drawer | Policy decisions, tool calls, scores shown to the customer |
| `api/` | Turn loop, tools, retrieval, traces, cancellation | A second reply policy for voice |
| Postgres | Session row, passages, traces | Audio recordings |
| Corpus files | Source policies checked into git | Runtime answers |

The customer transcript receives assistant text only. Scores, prompts, token counts, and cost render in the drawer from the trace event.

## Repository layout

```text
web/                  Next.js App Router UI
api/
  app.py              FastAPI app, SSE, interrupt
  graph/              LangGraph nodes, one file per stage
  tools/              verify_identity, get_subscription, get_contract,
                      search_knowledge, execute_action
  rag/                chunk, embed, ingest, confidence gate
  session.py          load and save the session row
  faults.py           demo fault injection
corpus/               markdown policies with YAML frontmatter
scripts/ingest.py     rebuild the passage index
AGENT.md
ARCHITECTURE.md
DECISIONS.md
PLAN.md
README.md
.env.example
```

## Runtime

| Concern | Choice |
| --- | --- |
| UI | Next.js, React, TypeScript, App Router |
| Agent API | FastAPI on a long-lived host |
| Orchestration | LangGraph graph matching the seven-stage turn loop |
| Primary store | Postgres with pgvector (sessions, passages, traces) |
| Chat transport | `POST` a turn, `GET` an SSE stream of events |
| Voice transport | Browser speech-to-text produces text. The same turn API and SSE stream reply. TTS audio is a separate stream the client can abort. |
| Models | One streaming chat model. One embedding model. One TTS model. Names come from env. |

Vercel hosts the UI. The API runs on a host that allows a connection to stay open for SSE and TTS (Railway, Fly, or Render). Serverless function timeouts are a poor fit for this stream.

## Session

One Postgres row per conversation. Chat and voice read and write that row. The shape is the session object in `AGENT.md`.

Additional columns the runtime needs:

```text
last_message_at
tool_results[].created_at     # freshness against tool_ttl_minutes (15)
active_turn_id                # the generation an interrupt cancels
```

Idle longer than 30 minutes changes the next assistant turn into a fresh greeting. Identity, summary, and tool results stay until their own TTL or until the user starts a new session.

A turn writes the assistant message only after the stream finishes or a fallback message is committed. A cancelled voice utterance is stored with `interrupted: true` and the partial text.

## Turn loop

LangGraph nodes, in order. A node is skipped when the session already holds a fresh result.

```mermaid
flowchart TD
  U[understand] -->|missing slot| Clarify[ask one question]
  U -->|out of scope| Esc[escalate]
  U -->|faq| R[search_knowledge]
  U -->|account or action| V[verify_identity]
  V -->|failed twice| Esc
  V --> S[get_subscription]
  S --> C[get_contract]
  C --> R
  R --> G[grounding gate]
  G -->|fail, first time| RW[rewrite query once]
  RW --> R
  G -->|fail, second time| Esc
  G -->|pass, action proposed| Wait[store pending_action and ask]
  G -->|pass, confirmation already stored| A[execute_action]
  G -->|pass, faq or account| Reply[reply]
  A --> Reply
  Reply --> Save[save session and trace]
  Esc --> Save
```

`execute_action` is unreachable on the turn that first proposes the action. The graph stores `pending_action` and ends. The next user message must be an explicit confirmation before the action node runs.

Each node emits a step event before it calls a tool, retrieval, or the model.

## Tools

In-process Python functions with the contracts in `AGENT.md`. They read a fixture map of customers, tiers, contracts, and invoices. They return structured results. The model never sees a path that invents a result.

Fixture set, enough for the worked turns:

| Customer | Secret | Tier | Contract |
| --- | --- | --- | --- |
| `ava@northstar.example` | `4242` | pro | active |
| `leo@northstar.example` | `1881` | enterprise | active |
| `mia@northstar.example` | `9000` | pro | past_due |

`execute_action` stores the `idempotency_key` (`session_id + action + turn_id`). A retry returns the original confirmation code.

Fault injection reads a request header `X-Simulate-Failure` with one of `llm_timeout`, `rate_limit`, `tool:get_contract`, `tool:execute_action`. The header exists so the demo can show fallbacks on purpose. It is disabled when `ENABLE_FAULTS` is unset.

## RAG

### Corpus

Markdown files under `corpus/`. Every file starts with:

```yaml
---
title: Plan changes
tier: [enterprise]
area: billing
source_url: /help/plan-changes
---
```

`tier: [all]` means the passage may be used for any plan. A tier-specific rule is tagged with the plans it applies to.

### Chunking

1. Split each file on `##` headings. The heading path is kept (`Plan changes / Seats`).
2. A section longer than 500 tokens is split on paragraphs with an 80-token overlap.
3. A section shorter than 40 tokens is merged into the next section of the same file.
4. Every chunk stores `title`, `heading`, `tier`, `area`, `source_url`, and the source file path.

Heading-sized chunks keep a policy rule intact. The overlap exists so a rule that starts at the bottom of a long section still appears in the next chunk.

### Index

- Embedding model from `EMBEDDING_MODEL` (default `text-embedding-3-small`, 1536 dimensions).
- Cosine distance in pgvector.
- `ingest.py` hashes each chunk and upserts. Unchanged chunks are not re-embedded.
- Metadata filter: `tier` contains the session tier or `all`. Filter first, then nearest neighbors, `top_k` 4.

### Query and gate

The retrieval query is the customer’s latest utterance plus tier and contract status. The gate is the one in `AGENT.md`:

- Top cosine similarity ≥ 0.72.
- A second check asks the chat model whether the top passage answers the question. A high score about a neighboring topic fails this check.
- The top two passages must not contradict. A contradiction escalates as `policy_conflict`.

One rewrite is allowed, then the turn escalates. Account facts still come from tools when those tools succeeded.

0.72 is a starting bar. `PLAN.md` includes a calibration pass on the worked turns before the demo.

Customer replies name the article title. The trace stores passage ids and scores.

## Streaming protocol

`POST /sessions/{id}/turns` accepts `{ text, channel: "chat" | "voice" }` and returns `202` with `turn_id`.

`GET /sessions/{id}/events` is an SSE stream for the life of the session.

| Event | Payload | Who renders it |
| --- | --- | --- |
| `step` | `{ name, label, status }` | Transcript status line |
| `token` | `{ text }` | Assistant bubble |
| `tool` | `{ name, status, latency_ms }` | Drawer, and the status line uses the customer-safe label only |
| `audio` | `{ turn_id, url }` | Voice player |
| `trace` | the observability object from `AGENT.md` | Drawer |
| `escalation` | handoff packet | Transcript line plus drawer |
| `error` | `{ type, message }` | Fallback bubble |
| `done` | `{ turn_id, interrupted }` | Close the bubble |

Step labels are the customer-safe strings from `AGENT.md`. The drawer uses the node name.

`POST /sessions/{id}/interrupt` sets `active_turn_id` cancelled, stops the graph task, and stops TTS. The client aborts audio playback in the same gesture.

## Voice

The microphone never uploads audio in this version. The browser speech recognizer emits a transcript, the UI draws the input waveform from an `AnalyserNode`, and the transcript is posted as a normal turn with `channel: "voice"`.

The reply is spoken from the TTS stream. A second analyser draws the output waveform. If the recognizer hears speech while audio is playing, the client calls `interrupt`, stops the audio element, and posts the new utterance. The cancelled turn is marked `interrupted` and is not appended as if it had finished.

Voice replies are generated from the same final text as chat, with markdown stripped and lists capped at three items.

## Observability

Each turn inserts a trace row and also sends it on SSE so the drawer updates live.

```text
trace_id, session_id, turn_id, channel
steps[] latency
retrieval query, top_score, passage_ids, gate
tools[] name, status, latency_ms
usage input_tokens, output_tokens, model
cost_usd
error
```

`cost_usd` is `input_tokens * PRICE_IN + output_tokens * PRICE_OUT`, divided by one million, plus TTS character cost when audio was produced. Prices live in env. The drawer labels the figure as an estimate.

## Failure behavior

Implemented as in `AGENT.md`.

| Failure | Runtime behavior |
| --- | --- |
| Model timeout, 12s | Cancel, retry once with a lower `max_tokens`. Second failure commits the fallback message and keeps the session. |
| Rate limit | Two retries with backoff, then an escalation offer. |
| Tool timeout or 5xx | One retry when `retryable` is true. Otherwise escalate `tool_unavailable`. |
| Action rejected | Surface `reason`. Do not call the tool again. |
| Interrupt | Stop generation and TTS. Keep partial text. |
| Empty or low-score retrieval | Refusal copy, then escalation. |

The SSE stream always ends with `error` or `done`. The UI replaces the status line with the fallback if the socket drops.

## Deployment and configuration

`.env.example` lists every variable, with no secrets committed.

```text
DATABASE_URL
CHAT_MODEL
EMBEDDING_MODEL
TTS_MODEL
OPENAI_API_KEY
PRICE_IN
PRICE_OUT
PRICE_TTS_PER_1K_CHARS
MIN_SCORE=0.72
LLM_TIMEOUT_MS=12000
TOOL_TTL_MINUTES=15
IDLE_RESET_MINUTES=30
ENABLE_FAULTS=
NEXT_PUBLIC_API_BASE_URL
```

Local run is `docker compose` for Postgres, `scripts/ingest.py`, `uvicorn`, and `next dev`. The hosted demo uses a managed Postgres with pgvector, the API host, and Vercel.

## What the README must explain

The README is the public version of this file plus `DECISIONS.md`: the diagram, the chunking steps, the confidence gate, the tool sequence, and the deploy URL. Keep this file as the longer internal picture. Keep the README short enough to read before a demo.
