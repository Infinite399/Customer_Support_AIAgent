# Northstar Support

Northstar Support is a customer-support agent for a subscription product with Free, Pro, and Enterprise plans. One session handles both typed chat and live voice. The same LangGraph loop checks who the customer is, reads the plan and contract, looks up help-center policy, and runs a simulated change only after the customer says yes.

**Live demo:** https://customer-support-ai-agent-kappa.vercel.app/

**API:** https://customersupportaiagent-production-14c9d7b2.up.railway.app/health

Behavior rules are in [AGENT.md](AGENT.md). Stack choices are in [DECISIONS.md](DECISIONS.md). Routes and the session object are in [ARCHITECTURE.md](ARCHITECTURE.md). The assignment is in [REQUIREMENT.md](REQUIREMENT.md).

## What to try

Use Chrome. Allow the microphone for voice, and use headphones so the recognizer does not hear the reply.

| Try this | What you should see |
| --- | --- |
| Can I add seats on Pro? | A help-center step, then an answer that cites “Plan changes”. No confirmation code. |
| What plan am I on? I’m ava@northstar.example and the code is 4242. | Account, plan, and contract steps. The reply says Pro and the renewal date. |
| Resend last month's invoice. Then, on the next turn, yes. | The first reply asks you to confirm. The second reply shows one confirmation code. Saying yes again returns that same code. |
| Do you support widgets? | A refusal, a low-confidence handoff, and no invented policy. |
| Voice, on Ava’s or Leo’s session: What plan am I on? | The bubble is tagged Voice. The plan is still the one already verified. |

There is no login screen. Identity is the email plus the last 4 digits, said in the conversation.

| Account | Email | Code | Plan | Contract |
| --- | --- | --- | --- | --- |
| Ava | ava@northstar.example | 4242 | Pro | active, renews 2026-03-01 |
| Leo | leo@northstar.example | 1881 | Enterprise | active, renews 2026-06-01 |
| Mia | mia@northstar.example | 9000 | Pro | past due |

## How this maps to the assignment

| Requirement | What this repo does |
| --- | --- |
| Streaming chat | `web/` shows the transcript. A turn is `POST /sessions/{id}/turns`. The stream is `GET /sessions/{id}/events`. |
| Live step status | The transcript shows only: Checking your account, Looking up your plan, Searching the help center, Preparing the change. |
| Voice, waveform, transcript, interruption | **Voice** uses the browser speech recognizer, shows a live caption and waveform, and posts text to the same API. **Stop speaking**, or talking over the agent, calls `POST /sessions/{id}/interrupt`. |
| Observability drawer | **Show trace** lists step latency, tools, retrieval, token counts, and an estimated cost. Scores and cost stay out of the customer bubble. |
| Vector store and grounding | FastAPI stores help-center passages in Postgres with pgvector. A policy answer needs a score of at least `0.72`, a check that the passage answers the question, and no contradiction between the top two passages. |
| Escalation | A weak match, a contradiction, an out-of-scope question, or two failed identity checks hands off to a specialist. The next message is answered on its own. |
| Tools | LangGraph calls `verify_identity`, `get_subscription`, `get_contract`, tier-filtered docs, and `execute_action`. Each call is shown while it runs. |
| Simulated action | A change is only proposed on the first turn. It runs on a later turn, after an explicit yes. A repeated yes returns the same confirmation code. |
| Timeouts, rate limits, tool failures | With `ENABLE_FAULTS=1`, the header `X-Simulate-Failure` can force `llm_timeout`, `rate_limit`, `tool:get_contract`, or `tool:execute_action`. The public service leaves this off. The session is kept. |
| Memory across chat and voice | Both channels use the same session id. After both have been used, the channel is `mixed`. |

## Architecture

The browser sends text and renders events. It does not decide policy. FastAPI runs one turn: route the question, call the tools that are needed, retrieve policy, and reply.

```mermaid
flowchart LR
  subgraph client [Next.js on Vercel]
    Chat[Transcript]
    Voice[Voice and waveforms]
    Drawer[Trace drawer]
  end

  subgraph api [FastAPI on Railway]
    Turns[Turn API]
    Graph[LangGraph loop]
    Tools[Mock account tools]
    Gate[Grounding gate]
  end

  DB[(Neon Postgres and pgvector)]

  Chat -->|POST turn| Turns
  Voice -->|transcript or interrupt| Turns
  Turns --> Graph
  Graph --> Tools
  Graph --> Gate
  Gate --> DB
  Turns -->|events| Chat
  Turns -->|trace| Drawer
  Turns --> DB
```

| Folder | What it owns |
| --- | --- |
| `web/` | Transcript, voice control, waveforms, trace drawer |
| `api/app.py` | Sessions, the event stream, interrupt |
| `api/graph/` | Router, tools, retrieval, escalation, reply |
| `api/tools/` | Ava, Leo, and Mia, and the tool contracts |
| `api/rag/` | Chunking, ingest, search, confidence gate |
| `corpus/` | Help-center articles |
| `serve.py` | Process start. It listens on Railway’s port |

A turn body is `{ "text", "channel": "chat" or "voice" }`. The API answers `202` with a `turn_id`, then streams `step`, `tool`, `token`, `trace`, `escalation`, `error`, and `done`. The page also reads the saved session, so the finished sentence still appears if the stream is slow.

If `DATABASE_URL` is missing or Postgres is down, sessions stay in process memory and disappear when the API stops. Cosine search needs Postgres and a completed ingest.

## Chunking and retrieval

Policy pages are short, so each chunk follows the article. See ADR-005 in [DECISIONS.md](DECISIONS.md).

Every file in `corpus/` starts with `title`, `tier`, `area`, and `source_url`. The splitter:

1. Splits on `##` headings. The stored path is `Title / Heading`.
2. Joins a section under 40 tokens to the next section. A short last section joins the previous one.
3. Splits a section over 500 tokens on paragraphs, with an 80-token overlap.
4. Hashes the text with the embedding model name. Unchanged chunks are not embedded again.

Search returns four passages. The tier filter keeps the customer’s plan and anything tagged `all`. A customer who has not verified yet searches `all` only. “Seats are an Enterprise change” is tagged `all`, so a Pro customer can still cite it. The enterprise procedure file is tagged `enterprise` only.

With `OPENAI_API_KEY` and a database, `python scripts/ingest.py` embeds the corpus and search uses cosine similarity in pgvector. The bar is `MIN_SCORE` (`0.72`). Without a key, search is word overlap over the same files and the trace says `lexical`.

## Tool order

The loop is `router → tools → retrieval → escalation → reply`. It skips a stage that the question does not need. A policy question does not check identity. An account-fact question does not search the help center after the tools have answered.

A tool result newer than 15 minutes is reused.

1. `verify_identity` — email or customer id, plus the last 4 digits. The reply never repeats the code, and it does not say which field was wrong. Two failures hand off as `identity_failed`.
2. `get_subscription` — plan, renewal date, seats.
3. `get_contract` — active, past due, or cancelled.
4. `get_tier_docs` — passages for this plan, or tagged `all`.
5. Grounding retrieval — the corpus search above.
6. `execute_action` — only on a later turn, after an explicit yes.

`execute_action` can send a password reset for any verified customer, resend an invoice for an active Pro or Enterprise contract, and change seats for an active Enterprise contract. The first turn only asks for a yes. The idempotency key is `session_id:action:proposal_turn_id`. A second yes returns the same confirmation code. A past-due or cancelled contract rejects the invoice or seat change.

## Confidence and failures

A policy sentence is spoken only when all of these pass:

- The top score is at least `0.72`, or the lexical stand-in clears its own overlap bar.
- A second check says the passage actually answers the question.
- The top two passages do not contradict each other.
- Account facts come from tools, not from articles.

A score or answer miss may rewrite the query once, using the customer’s words plus the known plan and contract. A second miss escalates as `low_confidence`. A contradiction or an out-of-scope question does not get that rewrite.

The customer hears: “I don't have a confirmed answer for that in the help center. I can connect you with a specialist, and I'll include what we already checked.”

Escalation reasons are `low_confidence`, `out_of_scope`, `identity_failed`, `tool_unavailable`, `policy_conflict`, and `customer_requested`. A verified identity remains for the next message.

| Failure | What the customer hears | What the loop does |
| --- | --- | --- |
| Model timeout | “This is taking longer than it should. Trying a shorter answer.” | One shorter retry, then the saved fallback. The session stays. |
| Rate limit | “We're at capacity for a moment. I can retry, or hand this to a specialist.” | Two short retries, then a **Hand this to a specialist** button. |
| Tool timeout or failure | “I couldn't reach {tool} just now.” | One retry when the error can be retried. The reply does not assume the contract is active. |
| Rejected action | The tool’s reason, plus an offer to hand it off. | The same arguments are not sent again. |

The public API leaves `ENABLE_FAULTS` empty. For a local failure demo, set `ENABLE_FAULTS=1` and send `X-Simulate-Failure` with `llm_timeout`, `rate_limit`, `tool:get_contract`, or `tool:execute_action`. The page does not send that header.

## Trade-offs

These are the choices recorded in [DECISIONS.md](DECISIONS.md).

**Voice is text in and speech out.** The browser turns speech into text and posts it to the same turn API. Audio is not uploaded. With `TTS_MODEL` empty, the browser speaks the reply and can be stopped mid-sentence.

**A change waits for yes.** The turn that proposes a write does not perform it. A later yes runs it once. Another yes returns the same confirmation code.

**Chunks follow headings.** Short policy pages stay intact. The `0.72` score is the starting bar for `text-embedding-3-small`. Word overlap exists so the loop can run before a key is set.

**One Postgres database.** Sessions, passages, and traces share the same database. If it is unreachable, the API uses memory for that process only.

**The drawer is an estimate.** Token counts cover the user text, the summary, and the reply. Cost uses `PRICE_IN` and `PRICE_OUT` per million tokens and is labeled an estimate. If those prices are blank, the drawer says the estimate is unavailable.

**Escalation does not page a person.** The handoff packet is stored and shown. There is no real login, billing, or human console.

**Two hosts.** The website is on Vercel. The API is on Railway because the event stream and cancellation need a process that stays up.

## Run it locally

You need Docker, Python 3.11, and Node.js.

```bash
docker compose up -d
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r api/requirements.txt
cp .env.example .env
python scripts/ingest.py
uvicorn api.app:app --reload --port 8000 --env-file .env
```

`scripts/ingest.py` reads `.env` itself. The API process does not, so the `--env-file` flag is required. Ingest needs `OPENAI_API_KEY` and `DATABASE_URL`. Leave `CHAT_MODEL` as `gpt-4o-mini` when the key is set. The customer sentences stay templates. That model is used by the grounding check.

In another terminal:

```bash
cd web
npm install
npm run dev
```

Open http://localhost:3000. The API is http://localhost:8000.

Copy `NEXT_PUBLIC_API_BASE_URL=http://localhost:8000` into `web/.env.local` before `npm run dev`. Do not put a slash at the end.

Typecheck from `web/`, where TypeScript is installed:

```bash
cd web
./node_modules/.bin/tsc --noEmit
```

## Environment variables

See [.env.example](.env.example). Secrets stay in `.env` and in the host settings. They are not committed.

| Variable | Role |
| --- | --- |
| `DATABASE_URL` | Postgres for sessions, passages, and traces. Use the direct Neon host, with `sslmode=require`. |
| `OPENAI_API_KEY` | Embeddings and the grounding check |
| `CHAT_MODEL` | `gpt-4o-mini` for the grounding check. Customer replies stay templates. |
| `EMBEDDING_MODEL` | `text-embedding-3-small` |
| `TTS_MODEL`, `TTS_VOICE` | Hosted speech. Leave `TTS_MODEL` empty to use the browser. |
| `PRICE_IN`, `PRICE_OUT`, `PRICE_TTS_PER_1K_CHARS` | Drawer cost estimate. Blank shows “Estimate unavailable”. |
| `MIN_SCORE` | Cosine bar, default `0.72` |
| `LLM_TIMEOUT_MS` | Model budget before the shorter retry. Default `12000`. |
| `TOOL_TTL_MINUTES` | How long a tool result stays fresh. Default `15`. |
| `IDLE_RESET_MINUTES` | When the next reply greets again. Default `30`. |
| `ENABLE_FAULTS` | `1` honors `X-Simulate-Failure`. Leave empty on the public API. |
| `NEXT_PUBLIC_API_BASE_URL` | API origin the browser calls. No trailing slash. |
| `CORS_ORIGINS` | Browser origin allowed to call the API. No trailing slash. |

## Deployment

The website and the API are separate.

| Piece | Host | Public address |
| --- | --- | --- |
| Website | Vercel, root directory `web` | https://customer-support-ai-agent-kappa.vercel.app/ |
| API | Railway, repository root, start command `python serve.py` | https://customersupportaiagent-production-14c9d7b2.up.railway.app |
| Database | Neon Postgres with pgvector | Connection string in `DATABASE_URL` only |

On Vercel, `NEXT_PUBLIC_API_BASE_URL` is the Railway origin with no trailing slash. It is copied into the site at build time, so change it and redeploy.

On Railway, set `OPENAI_API_KEY`, `CHAT_MODEL=gpt-4o-mini`, the direct Neon `DATABASE_URL`, and `CORS_ORIGINS` to `https://customer-support-ai-agent-kappa.vercel.app`. Leave `ENABLE_FAULTS` and `TTS_MODEL` empty. The custom start command is `python serve.py`.

Run `python scripts/ingest.py` once against the Neon URL after the corpus is final. Run it again if the embedding model changes.
