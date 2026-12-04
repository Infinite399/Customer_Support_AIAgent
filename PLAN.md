# Plan

Build order for the Customer Support AI Agent. Each phase ends with something you can run. Behavior is defined in `AGENT.md`, shape in `ARCHITECTURE.md`, and locked choices in `DECISIONS.md`.

Do the phases in order. Later phases assume the session row, the event stream, and the tool contracts already exist.

## Done means

The submission is complete when all three deliverables exist:

- A GitHub repo with source, `.env.example`, and a README that covers the diagram, chunking, the confidence gate, and the trade-offs in `DECISIONS.md`.
- A public URL where chat, voice, the tool sequence, a low-confidence escalation, and a forced tool failure all work.
- A 5–8 minute Loom with screen and webcam, following the demo script at the bottom of this file.

## Phase 1 — Skeleton and session

Stand up the processes and the shared session before any model calls.

- [ ] `web/` Next.js app and `api/` FastAPI app, with CORS aimed at the web origin.
- [ ] Docker Compose for Postgres with pgvector. Schema for `sessions`, `passages`, `traces`.
- [ ] `POST /sessions`, `GET /sessions/{id}` returning the session object from `AGENT.md`.
- [ ] `.env.example` listing every variable in `ARCHITECTURE.md`.
- [ ] Health check that fails when the database is unreachable.

**Exit:** Creating a session in the UI and refreshing the page shows the same `session_id`.

## Phase 2 — Corpus and retrieval

- [ ] Write the corpus that the worked turns need: seat changes (enterprise only), invoices, password reset, plan summaries for free, pro, and enterprise, and one article that nearly matches an out-of-scope feature so the gate has a near-miss.
- [ ] Tag each file with `title`, `tier`, `area`, and `source_url`.
- [ ] `scripts/ingest.py` splits on `##`, then at 500 tokens with an 80-token overlap, and upserts by content hash.
- [ ] `search_knowledge(query, tier, top_k=4)` filters by tier and returns id, title, text, source url, and cosine similarity.
- [ ] Grounding gate: score ≥ `MIN_SCORE`, answer check, contradiction check, one rewrite, then fail.

**Exit:** "Can I add seats on Pro?" retrieves the enterprise seat article and fails the tier filter or is cited as enterprise-only. A question about a feature that is not in the corpus fails the gate after one rewrite. Record the calibrated `MIN_SCORE` in `DECISIONS.md` if it moves off 0.72.

## Phase 3 — Tools and the turn graph

- [ ] Fixtures for Ava (pro, active), Leo (enterprise, active), and Mia (pro, past due), with the secrets from `ARCHITECTURE.md`.
- [ ] `verify_identity`, `get_subscription`, `get_contract`, `execute_action` with the schemas and idempotency rule in `AGENT.md`.
- [ ] LangGraph wired to the stages in `ARCHITECTURE.md`. `execute_action` runs only when `pending_action` matches an explicit confirmation.
- [ ] Skip a tool when the session holds a result newer than 15 minutes.
- [ ] Update the rolling summary, under 80 words, at the end of the turn.

**Exit:** The three account fixtures pass verify, subscription, and contract in a unit test. A past-due contract rejects `resend_invoice`. A repeated action key returns the same confirmation code.

## Phase 4 — Streaming chat and the drawer

- [ ] `POST /sessions/{id}/turns` and `GET /sessions/{id}/events` with the event types in `ARCHITECTURE.md`.
- [ ] Chat transcript that streams tokens and shows the customer-safe step label.
- [ ] Collapsible drawer that shows the trace: steps, retrieval score, passage ids, tool latency, token counts, and estimated cost.
- [ ] Persist the assistant message only when the stream completes or a fallback is committed.
- [ ] Switching the drawer open during a turn does not drop tokens.

**Exit:** Ask Ava’s account a policy question and watch `verify` skipped or run, retrieval, and the reply. The drawer shows a score and a cost estimate. The transcript does not show the score.

## Phase 5 — Voice and interruption

- [ ] Voice toggle on the same session. Browser speech recognition posts text with `channel: "voice"`.
- [ ] Input and playback waveforms via `AnalyserNode`.
- [ ] TTS stream for the final reply. Strip markdown before synthesis.
- [ ] Barge-in calls `POST /sessions/{id}/interrupt`, stops playback, cancels the graph task, and stores the partial utterance as `interrupted`.
- [ ] The next utterance uses the existing identity and summary.

**Exit:** Start a voice answer, interrupt with "I meant enterprise," and see the cancelled partial plus a new turn that still knows who is verified.

## Phase 6 — Failures

- [ ] Model timeout at 12 seconds, one retry with a smaller token budget, then the fallback sentence from `AGENT.md`.
- [ ] Rate limit: two backoff retries, then an escalation offer.
- [ ] Tool failure: one retry if retryable, otherwise `tool_unavailable` and the handoff packet in the drawer.
- [ ] `X-Simulate-Failure` header behind `ENABLE_FAULTS`, covering `llm_timeout`, `rate_limit`, and `tool:get_contract`.
- [ ] SSE always terminates with `error` or `done`.

**Exit:** Forcing `tool:get_contract` on a verified user produces the contract-unavailable line, does not assume `active`, and shows the handoff packet. The session still accepts a new message.

## Phase 7 — Ship

- [ ] Deploy Postgres, the API host, and the Vercel app. Point `NEXT_PUBLIC_API_BASE_URL` at the API.
- [ ] Run ingest against the hosted database.
- [ ] Confirm faults are off on the public demo unless you flip them from the UI for the recording.
- [ ] README: architecture diagram, chunking, gate, tool sequence, trade-offs, local setup, and the live URL.
- [ ] Record the Loom with the script below. Stay inside 5–8 minutes.

**Exit:** A person with the URL can complete the demo script without your machine running.

## Worked turns to run before you record

These are the acceptance tests from `AGENT.md`. All of them should pass on the deployed URL.

| # | Say this | Expect |
| --- | --- | --- |
| 1 | "Can I add seats on Pro?" | Grounded answer, article title, no `execute_action` |
| 2 | "What plan am I on?" as Ava, secret `4242` | Verify, then Pro and the renewal date |
| 3 | Wrong secret twice | Escalate `identity_failed` |
| 4 | "Resend last month's invoice" as Ava | Confirmation question, then a confirmation code only after yes |
| 5 | Same action as Mia | Blocked because the contract is past due |
| 6 | A feature that is not in the corpus | Refusal copy and `low_confidence` after one retry |
| 7 | Voice barge-in: "wait, I meant enterprise" | Playback stops, session stays verified, new turn runs |
| 8 | Simulated `get_contract` timeout | Fallback line, no assumed status, `tool_unavailable` |

## Loom script

Talk while you do the thing. The drawer should be visible for the retrieval and the failure.

| Time | Show |
| --- | --- |
| 0:00–0:40 | The diagram. One session, two channels, graph, pgvector. |
| 0:40–2:00 | Chat turn 1. Point at the step labels and the score in the drawer. |
| 2:00–3:30 | Turn 4. Identity, subscription, contract, then the confirmation pause before the action runs. |
| 3:30–4:30 | Turn 6. The gate fails, the reply refuses, the handoff packet appears. |
| 4:30–6:00 | Voice toggle, waveform, and turn 7 interruption. |
| 6:00–7:00 | Turn 8 forced tool failure. Show the session still alive. |
| 7:00–7:40 | Chunking and the two trade-offs you most want remembered: text-in voice, and confirm-then-act. |

Stop at eight minutes even if a section ran long. Cut the architecture intro before you cut the interruption or the failure.

## Suggested sequence if time is short

Phases 1–4 produce a gradable chat agent. Phase 5 is required by the assignment, so do a thin version (browser STT, abortable TTS, one interrupt path) before polishing the drawer. Phase 6 can ship with a single forced failure, `tool:get_contract`, if the model-timeout path is still unfinished. Do not trade away Phase 7. An undeployed demo does not meet the submission.
