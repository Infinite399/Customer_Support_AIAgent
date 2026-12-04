# Northstar Support

Northstar Support is a customer-support agent for a subscription product with free, pro, and enterprise plans. One session serves both streaming chat and live voice. The same LangGraph loop verifies the account, reads the plan and contract, retrieves help-center policy, and runs a simulated change only after the customer confirms it.

Behavior rules are in [AGENT.md](AGENT.md). Stack choices are in [DECISIONS.md](DECISIONS.md). Folder layout and the event contract are in [ARCHITECTURE.md](ARCHITECTURE.md). The assignment is in [REQUIREMENT.md](REQUIREMENT.md).

**Live demo:** not deployed yet. Replace this line with the public URL before submission.

## How this maps to REQUIREMENT.md

| Requirement | What this repo does |
| --- | --- |
| 1. Next.js chat over a stream | `web/` renders the transcript. Turns are `POST /sessions/{id}/turns`. Output is SSE on `GET /sessions/{id}/events`. |
| 1. Live step status | The graph emits `step` events. The transcript shows only the customer labels: Checking your account, Looking up your plan, Searching the help center, Preparing the change. |
| 1. Voice toggle, waveform, transcript, interruption | The composer **Voice** control uses the browser speech recognizer. The panel shows the live caption and an `AnalyserNode` waveform. **Stop speaking** or talking over the agent calls `POST /sessions/{id}/interrupt` and stops playback. |
| 1. Observability drawer | The `trace` event carries step latency, tool results, the retrieval record, token counts, `cost_usd` (labeled an estimate), the rolling summary, and any error. The drawer also shows the escalation packet. Those fields stay out of the customer transcript. |
| 2. Backend and vector store | FastAPI in `api/`. Postgres with pgvector stores sessions, passages, and traces. Policy lives in `corpus/`. |
| 2. Confidence and escalation | The grounding gate requires a score at or above `MIN_SCORE`, an answer check, and no contradiction. A miss may rewrite the query once. Low confidence, a policy conflict, and out-of-scope questions escalate. |
| 3. Multi-step tools | LangGraph calls `verify_identity`, `get_subscription`, `get_contract`, tier-filtered docs, and `execute_action`. Each call streams a `tool` event. |
| 3. Simulated action | `execute_action` runs only on a later turn, after an explicit yes, and replays the same confirmation code for the same idempotency key. |
| 4. Timeouts, rate limits, tool failures | `ENABLE_FAULTS=1` plus `X-Simulate-Failure` demos `llm_timeout`, `rate_limit`, `tool:get_contract`, and `tool:execute_action`. The customer hears a specific sentence, and the session row is kept. |
| 4. Memory across chat and voice | Both channels post to the same `session_id`. Identity, tool results, and the summary stay. The channel becomes `mixed`. |
| Deliverable: repo, `.env.example`, README | This file, [.env.example](.env.example), and the source tree. |
| Deliverable: live URL | The line at the top of this file. It is still a placeholder. |
| Deliverable: 5–8 minute Loom | The script at the bottom. Screen and webcam. Chat, voice with a barge-in, the tool sequence, and the grounding gate. |

## Architecture overview

The browser never decides policy. Next.js posts text and renders server-sent events. FastAPI owns the turn, the tools, retrieval, and cancellation. [ARCHITECTURE.md](ARCHITECTURE.md) is the source for routes, the event names, and the session object.

```mermaid
flowchart LR
  subgraph client [Next.js]
    Chat[Transcript and composer]
    Voice[Voice toggle and waveforms]
    Drawer[Observability drawer]
  end

  subgraph api [FastAPI]
    Turns[Turn API]
    Graph[LangGraph loop]
    Tools[Mock account tools]
    Gate[Grounding gate]
  end

  DB[(Postgres and pgvector)]

  Chat -->|POST turn| Turns
  Voice -->|transcript or interrupt| Turns
  Turns --> Graph
  Graph --> Tools
  Graph --> Gate
  Gate --> DB
  Turns -->|SSE| Chat
  Turns -->|SSE| Drawer
  Turns --> DB
```

| Piece | Responsibility |
| --- | --- |
| `web/` | Transcript, voice toggle, waveforms, drawer |
| `api/app.py` | Sessions, SSE, interrupt, optional TTS |
| `api/graph/` | Router, tools, retrieval, escalation, reply |
| `api/tools/` | Fixture accounts and the tool contracts |
| `api/rag/` | Chunking, ingest, search, confidence gate |
| `corpus/` | Help-center articles checked into git |
| Postgres | Sessions, passages, and traces when `DATABASE_URL` is reachable |

A turn is `POST /sessions/{id}/turns` with `{text, channel: "chat" | "voice"}`. The response is `202` and a `turn_id`. `GET /sessions/{id}/events` is the SSE stream: `step`, `tool`, `token`, `trace`, `escalation`, `error`, and `done`. `POST /sessions/{id}/interrupt` cancels the active turn and the client stops speech.

If Postgres is down, the API keeps the session in process memory so local chat still runs. That memory ends when the process stops. Ingest and cosine search need the database. `GET /health` reports that the process is up.

## Chunking and RAG strategy

Policy is a set of short rules, so chunks follow the article. This is [DECISIONS.md](DECISIONS.md) ADR-005.

Each markdown file has YAML frontmatter: `title`, `tier`, `area`, and `source_url`. The splitter:

1. Splits on `##` headings. The stored heading path is `Title / Heading`.
2. Merges a section under 40 tokens into the next section. A short trailing section joins the previous one.
3. Splits a section over 500 tokens on paragraphs, with an 80-token overlap (`cl100k_base`).
4. Hashes content together with the embedding model name, so a model change re-embeds and an unchanged chunk is skipped.

Retrieval asks for four neighbors. The tier filter keeps passages tagged with the session tier or `all`. An unverified session searches `all` only. Cross-plan rules, including “seats are an Enterprise change,” are tagged `all`, so a Pro customer can cite them. The enterprise procedure file is tagged `enterprise` only.

Without `OPENAI_API_KEY`, search is a local word-overlap stand-in over the same corpus so the demo runs before a key is set. That score is lexical, and the retrieval record says `lexical`. With a key, `scripts/ingest.py` writes embeddings and the gate uses cosine distance in pgvector (`1 -` the pgvector distance). The cosine bar is `MIN_SCORE` (0.72) and is still uncalibrated on a live index.

## Tool orchestration

The graph is `router → tools → retrieval → escalation → reply`, and it skips a stage when that stage is not needed. A policy question goes to retrieval and does not verify identity. An account question runs the tools, then skips retrieval when the answer is an account fact. This follows [AGENT.md](AGENT.md) and ADR-006.

Tools run in this order, and a result newer than `TOOL_TTL_MINUTES` (15) is reused:

1. `verify_identity` — email or customer id, plus the last 4 digits. The secret is never echoed, and the reply does not say which field was wrong. Two failures escalate as `identity_failed`.
2. `get_subscription` — tier, renewal date, seats.
3. `get_contract` — active, past due, or cancelled.
4. `get_tier_docs` — mock passages filtered to the session tier or `all`.
5. The grounding retrieval — the corpus search described above. This is the confidence gate.
6. `execute_action` — only on a later turn, after an explicit yes.

`execute_action` supports `send_password_reset` for any verified customer, `resend_invoice` for an active pro or enterprise contract, and `update_seat_count` for an active enterprise contract. The proposal turn asks for a yes and stores `pending_action`. The idempotency key is `session_id:action:proposal_turn_id`. A repeated yes returns the same confirmation code. A past-due or cancelled contract rejects invoice and seat changes inside the tool.

| Account | Email | Secret | Plan | Contract |
| --- | --- | --- | --- | --- |
| Ava | ava@northstar.example | 4242 | pro | active, renews 2026-03-01 |
| Leo | leo@northstar.example | 1881 | enterprise | active |
| Mia | mia@northstar.example | 9000 | pro | past due |

Chat and voice write the same session row. A plan looked up in chat is still there when the next utterance is spoken, and the session channel becomes `mixed`.

## Confidence and guardrails

A policy answer is spoken only when every check passes:

- The top cosine score is at least `MIN_SCORE` (0.72). The lexical stand-in uses its own overlap bar and labels the method `lexical`.
- A second check says the top passage actually answers the question. A near-topic article fails this check.
- The top two passages do not contradict each other.
- Account facts come from tools, not from passages.

A score or answer miss may rewrite the query once, using the customer’s words plus the known tier and contract. A second miss escalates as `low_confidence`. Contradiction and out-of-scope questions do not get that rewrite. An empty index fails closed.

The customer hears: “I don't have a confirmed answer for that in the help center. I can connect you with a specialist, and I'll include what we already checked.” The handoff line names the tier or account status and the question. The drawer receives the packet: reason, customer id or `unverified`, tier, contract, tools and statuses, passage titles, and the unresolved question.

Escalation reasons are `low_confidence`, `out_of_scope`, `identity_failed`, `tool_unavailable`, `policy_conflict`, and `customer_requested`. The packet is for that turn. The next message is answered on its own, and a verified identity remains.

Other failures:

| Failure | What the customer hears | What the loop does |
| --- | --- | --- |
| Model timeout | “This is taking longer than it should. Trying a shorter answer.” Then the saved-place fallback. | `LLM_TIMEOUT_MS` is the configured budget (12s). The demo fault `llm_timeout` retries once, then keeps the session. With `CHAT_MODEL` blank, replies are templates and do not call a live chat model. |
| Rate limit | “We're at capacity for a moment. I can retry, or hand this to a specialist.” | Two short backoff attempts, then a **Hand this to a specialist** button on that message. |
| Tool timeout or failure | “I couldn't reach {tool} just now.” | One retry when the failure is retryable. If that fails, escalate `tool_unavailable`. The reply does not assume the contract is active. |
| Rejected action | The tool’s reason, plus an offer to hand it off. | Do not call the tool again with different arguments. |

Set `ENABLE_FAULTS=1` and send `X-Simulate-Failure` on the turn POST to demo `llm_timeout`, `rate_limit`, `tool:get_contract`, or `tool:execute_action`. Leave `ENABLE_FAULTS` empty on a public demo. The UI does not send that header. Each tool function also accepts `simulate=timeout`, `unavailable`, or `retryable` for tests.

## Key trade-offs

These are the accepted choices in [DECISIONS.md](DECISIONS.md).

**Text in, speech out (ADR-003).** Voice uses the browser speech recognizer and posts text on the same turn API. Raw audio is not uploaded. Chrome and headphones are the reliable demo setup, because the recognizer can otherwise hear the agent. Hosted TTS is optional: with `TTS_MODEL` unset, the browser speaks each finished sentence and can be cancelled mid-utterance.

**Confirm, then act (ADR-006).** A write never runs on the turn that proposes it. The demo has an extra “yes,” and a second yes returns the same confirmation code.

**Heading chunks plus a hard score (ADR-005).** Structure stays intact on short policy pages. The 0.72 bar is a starting point for `text-embedding-3-small` and should be recalibrated after a real ingest. The lexical stand-in lets the loop run with no key. It is a stand-in for the cosine gate.

**One Postgres database (ADR-004).** Sessions, passages, and traces share pgvector so a channel switch and a refresh see the same row. Pinecone or Qdrant would still need a session store. When the database is down, the API falls back to process memory.

**The drawer is an estimate (ADR-008).** Token counts are measured on the user text, the summary, and the reply. Cost is `PRICE_IN` and `PRICE_OUT` per million tokens and is labeled an estimate. Similarity scores stay in the retrieval record, not in the transcript.

**Escalation does not page a person (ADR-010).** The packet is stored and shown. There is no real auth, billing, human console, or saved call audio.

**Two deploy targets (ADR-009).** Next.js can sit on Vercel. FastAPI needs a long-lived host because the SSE connection and cancellation outlive a typical serverless limit.

## Setup and run

Requirements: Docker, Python 3.11, and Node.js.

```bash
docker compose up -d
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r api/requirements.txt
cp .env.example .env

# Optional until OPENAI_API_KEY is set. Required for cosine search.
python scripts/ingest.py

uvicorn api.app:app --reload --port 8000
```

In another terminal:

```bash
cd web
npm install
npm run dev
```

Open http://localhost:3000. The API is http://localhost:8000. Health is `GET /health`.

The API reads the root `.env` when that file is loaded before `uvicorn`. Next.js reads `NEXT_PUBLIC_API_BASE_URL` from the environment that starts `npm run dev`, or from `web/.env.local`.

Typecheck the UI from the app directory, where TypeScript is installed:

```bash
cd web
./node_modules/.bin/tsc --noEmit
```

Try “Can I add seats on Pro?” for a grounded policy answer, then Ava’s plan question with email `ava@northstar.example` and secret `4242`. Say yes only after the confirmation question. “Do you support widgets?” is the low-confidence case.

Voice is the **Voice** control in the composer. Allow the microphone in Chrome. Headphones keep barge-in from hearing the reply. **Stop speaking**, or talking over the agent, calls interrupt.

## Environment variables

See [.env.example](.env.example).

| Variable | Role |
| --- | --- |
| `DATABASE_URL` | Postgres for sessions, passages, and traces |
| `OPENAI_API_KEY` | Embeddings, the grounding judge, and hosted TTS |
| `CHAT_MODEL` | Chat model name. Blank uses template replies |
| `EMBEDDING_MODEL` | Default `text-embedding-3-small` |
| `TTS_MODEL`, `TTS_VOICE` | Hosted speech. Blank uses the browser |
| `PRICE_IN`, `PRICE_OUT`, `PRICE_TTS_PER_1K_CHARS` | Drawer cost estimate |
| `MIN_SCORE` | Cosine bar, default `0.72` |
| `LLM_TIMEOUT_MS` | Configured model budget before the shorter retry |
| `TOOL_TTL_MINUTES` | How long a tool result stays fresh |
| `IDLE_RESET_MINUTES` | When the next reply greets again |
| `ENABLE_FAULTS` | `1` enables `X-Simulate-Failure` |
| `NEXT_PUBLIC_API_BASE_URL` | API origin the browser calls |
| `CORS_ORIGINS` | Comma-separated browser origins |

## Deployment notes

The click-by-click path is in [DEPLOYMENT.md](DEPLOYMENT.md). Two hosts, one database (ADR-009).

- **Web:** Vercel for the Next.js app. Set `NEXT_PUBLIC_API_BASE_URL` to the public API origin.
- **API:** a long-lived host (Railway, Fly, or Render). SSE and interruption need a process that stays up. Set `CORS_ORIGINS` to the Vercel origin.
- **Data:** managed Postgres with pgvector. Run `python scripts/ingest.py` against that `DATABASE_URL` after the corpus is final. Re-run it when the embedding model changes.
- Leave `ENABLE_FAULTS` empty on the public service. Turn it on only for a recorded failure.
- Recalibrate `MIN_SCORE` on the hosted embeddings before calling the demo done. If the bar moves, change `.env.example` and record the reason in `DECISIONS.md`.
- Put the public URL in the line at the top of this file.

## What the Loom video should show

The spoken script is in [LOOM.md](LOOM.md). Record screen and webcam. Stay inside 5–8 minutes. If a section runs long, shorten the architecture intro before you cut the interruption or the tool failure. Keep the drawer open for retrieval and for the failure.

| Time | Show |
| --- | --- |
| 0:00–0:40 | One session, two channels, the graph, and pgvector. |
| 0:40–2:00 | “Can I add seats on Pro?” Point at the step label and the drawer: latency, tokens, and the cost estimate. The transcript cites the article and does not run a change. |
| 2:00–3:30 | “Resend last month's invoice” as Ava (`4242`). Identity, plan, and contract run, then the agent waits. Say yes and show one confirmation code. |
| 3:30–4:30 | “Do you support widgets?” The reply refuses, the chip says low confidence, and the handoff is in the drawer. |
| 4:30–6:00 | Voice toggle, both waveforms, and a barge-in (“wait, I meant enterprise”). Playback stops. The same session is still verified. |
| 6:00–7:00 | Forced `get_contract` failure. The reply does not assume the contract is active, and the next message still sends. |
| 7:00–7:40 | Chunking in one sentence, then the two trade-offs to leave them with: voice is text in and speech out, and a change waits for an explicit yes. |
