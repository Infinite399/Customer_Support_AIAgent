What You'll Build

Design, build, and deploy a fullstack Customer Support AI Agent that handles real-time interactions across both streaming chat and live voice modes:
1. Dual-Interface UI & Observability: A React/Next.js chat experience (SSE or WebSockets) with live step status updates, a real-time voice toggle featuring audio waveform feedback, live transcripts, and smooth interruption handling, plus a collapsible observability drawer surfacing prompt traces, latency metrics, token counts, and estimated cost.
2. RAG & Grounding Engine: A FastAPI or Node.js backend connected to a vector database (such as Pinecone, Qdrant, or pgvector) over support policies, backed by confidence thresholds or secondary verification checks that escalate low-confidence or out-of-scope questions.
3. Multi-Step Tool Orchestration: An autonomous reasoning loop (such as LangGraph, Mastra, or a custom state machine) chaining at least three mock tools to verify user identity, subscription tier, and contract status; pull tier-specific docs or guides; and execute a simulated action, while streaming real-time tool progress to the UI.
4. Resilience & State Management: Graceful fallback states for upstream LLM timeouts, rate limits, or simulated tool failures, with seamless session memory carried across chat and voice.


Deliverables:

You have to build, ship, and submit the following:
GitHub Repository: Full source code, .env.example, and a sharp README.md walking through your architecture, chunking choices, and key trade-offs.
Live Demo Link: A deployed, working URL so we can take it for a spin.
Loom Walkthrough (5–8 minutes): A screen + webcam demo showcasing live chat and voice (including interruption handling), multi-step tool execution, and your RAG and guardrail design.