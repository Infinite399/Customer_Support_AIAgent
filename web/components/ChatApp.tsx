"use client";

import { useEffect, useRef, useState } from "react";
import { Waveform } from "@/components/Waveform";
import {
  createSession,
  interruptTurn,
  loadSession,
  sendTurn,
  subscribe,
  type AgentEvent,
  type StoredSession,
  type TraceEvent,
} from "@/lib/sessionEvents";
import { VoiceEngine, type VoicePhase } from "@/lib/voice";

type StepRow = { name: string; label: string; status: string };
type ToolRow = { name: string; status: string; latencyMs: number | null; gate?: string };
type Notice = { message: string; kind: string; offer?: "specialist" };
type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  channel: "chat" | "voice";
  steps: StepRow[];
  tools: ToolRow[];
  notices: Notice[];
  escalated: boolean;
  escalationReason: string | null;
};
type DrawerTrace = TraceEvent & { packet?: Record<string, unknown> | null };

const SESSION_KEY = "northstar.sessionId";

const SUGGESTIONS = [
  "Can I add seats on Pro?",
  "What plan am I on? ava@northstar.example 4242",
  "Resend last month's invoice ava@northstar.example 4242",
];

const TOOL_LABELS: Record<string, string> = {
  verify_identity: "Account check",
  get_subscription: "Plan",
  get_contract: "Contract",
  search_knowledge: "Help center",
  get_tier_docs: "Plan docs",
  execute_action: "Change",
};

export function ChatApp() {
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [session, setSession] = useState<StoredSession | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [traces, setTraces] = useState<DrawerTrace[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [banner, setBanner] = useState<string | null>(null);
  const [voiceOn, setVoiceOn] = useState(false);
  const [voiceStarting, setVoiceStarting] = useState(false);
  const [voicePhase, setVoicePhase] = useState<VoicePhase>("listening");
  const [caption, setCaption] = useState("");
  const [meters, setMeters] = useState<{ input: AnalyserNode | null; output: AnalyserNode | null }>({ input: null, output: null });
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const voiceRef = useRef<VoiceEngine | null>(null);
  const voiceLock = useRef(false);
  const voiceOnRef = useRef(false);
  const muteRef = useRef(false);
  const busyRef = useRef(false);
  const skipRef = useRef(0);
  const packetRef = useRef<Record<string, unknown> | null>(null);
  const sessionRef = useRef<string | null>(null);
  const ignoreRef = useRef(false);
  const acceptStreamRef = useRef(true);
  const pollRef = useRef<number | null>(null);
  const savedRepliesRef = useRef(0);

  useEffect(() => {
    sessionRef.current = sessionId;
  }, [sessionId]);

  useEffect(() => {
    busyRef.current = busy;
  }, [busy]);

  useEffect(() => {
    voiceOnRef.current = voiceOn;
  }, [voiceOn]);

  useEffect(() => () => voiceRef.current?.stop(), []);

  useEffect(() => {
    const wide = window.matchMedia("(min-width: 900px)");
    const apply = () => setDrawerOpen(wide.matches);
    apply();
    wide.addEventListener("change", apply);
    return () => wide.removeEventListener("change", apply);
  }, []);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ block: "end" });
  }, [messages, busy]);

  useEffect(() => {
    let cancelled = false;
    async function boot() {
      try {
        const stored = window.sessionStorage.getItem(SESSION_KEY);
        const existing = stored ? await loadSession(stored) : null;
        if (cancelled) return;
        const id = existing?.session_id ?? (await createSession());
        if (cancelled) return;
        window.sessionStorage.setItem(SESSION_KEY, id);
        const loaded = existing ?? (await loadSession(id));
        if (cancelled) return;
        const history = toMessages(loaded?.messages ?? []);
        savedRepliesRef.current = history.filter((message) => message.role === "assistant").length;
        skipRef.current = savedRepliesRef.current;
        setSession(loaded);
        setMessages(history);
        setSessionId(id);
        setBanner(null);
      } catch {
        if (!cancelled) setBanner("The support service is not reachable. Start the API, then refresh.");
      }
    }
    void boot();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!sessionId) return;
    ignoreRef.current = false;
    return subscribe(sessionId, (event) => {
      if (ignoreRef.current) return;
      if (skipRef.current > 0) {
        if (event.type === "done") skipRef.current -= 1;
        return;
      }
      if (event.type === "step") {
        if (!acceptStreamRef.current) return;
        setMessages((current) => updateAssistant(current, (message) => ({
          ...message,
          steps: upsertStep(message.steps, event),
        })));
      } else if (event.type === "tool") {
        if (!acceptStreamRef.current) return;
        setMessages((current) => updateAssistant(current, (message) => ({
          ...message,
          tools: upsertTool(message.tools, event),
        })));
      } else if (event.type === "token") {
        if (!acceptStreamRef.current) return;
        if (voiceOnRef.current && !muteRef.current) voiceRef.current?.push(event.text);
        setMessages((current) => updateAssistant(current, (message) => ({
          ...message,
          content: message.content + event.text,
        })));
      } else if (event.type === "error" && event.message) {
        const notice = { message: event.message, kind: event.errorType, offer: event.offer };
        setMessages((current) => updateAssistant(current, (message) => ({
          ...message,
          notices: message.notices.some((item) => item.message === notice.message) ? message.notices : [...message.notices, notice],
        })));
      } else if (event.type === "escalation") {
        packetRef.current = event.packet;
        const reason = typeof event.packet.reason === "string" ? event.packet.reason : "low_confidence";
        setMessages((current) => updateAssistant(current, (message) => ({ ...message, escalated: true, escalationReason: reason })));
      } else if (event.type === "trace") {
        const packet = packetRef.current;
        packetRef.current = null;
        setTraces((current) => [...current, { ...event, packet }]);
      } else if (event.type === "done") {
        if (muteRef.current || event.interrupted) {
          muteRef.current = false;
          voiceRef.current?.haltSpeech();
        } else {
          voiceRef.current?.flush();
        }
        setBusy(false);
        const id = sessionRef.current;
        if (id) {
          loadSession(id).then((next) => {
            if (next && sessionRef.current === id) setSession(next);
          }).catch(() => undefined);
        }
      }
    });
  }, [sessionId]);

  async function toggleVoice() {
    if (voiceLock.current) return;
    if (voiceOn) {
      voiceRef.current?.stop();
      voiceRef.current = null;
      setVoiceOn(false);
      setCaption("");
      setMeters({ input: null, output: null });
      return;
    }
    if (!VoiceEngine.supported()) {
      setBanner("Voice needs Chrome, or another browser with the Web Speech API.");
      return;
    }
    voiceLock.current = true;
    setVoiceStarting(true);
    const engine = new VoiceEngine({
      onPhase: setVoicePhase,
      onCaption: setCaption,
      onMeters: (input, output) => setMeters({ input, output }),
      onError: (message) => setBanner(message),
      onUtterance: (text) => void submit(text, "voice"),
    });
    try {
      await engine.start();
      voiceRef.current = engine;
      setVoiceOn(true);
      setBanner(null);
    } catch {
      engine.stop();
      setBanner("Microphone permission is blocked. You can keep typing in this session.");
    } finally {
      voiceLock.current = false;
      setVoiceStarting(false);
    }
  }

  async function startFresh() {
    ignoreRef.current = true;
    voiceRef.current?.haltSpeech();
    setBanner(null);
    setBusy(false);
    setMessages([]);
    setTraces([]);
    savedRepliesRef.current = 0;
    setSession(null);
    packetRef.current = null;
    skipRef.current = 0;
    try {
      const id = await createSession();
      window.sessionStorage.setItem(SESSION_KEY, id);
      setSessionId(id);
      setSession(await loadSession(id));
    } catch {
      setBanner("Could not start a new session.");
    }
  }

  async function submit(text: string, channel: "chat" | "voice" = "chat") {
    const trimmed = text.trim();
    const id = sessionRef.current;
    if (!trimmed || !id) return;
    if (channel === "chat") voiceRef.current?.haltSpeech();
    if (busyRef.current) {
      muteRef.current = true;
      voiceRef.current?.haltSpeech();
      try {
        await interruptTurn(id);
      } catch {
        /* The turn may already have finished while speech was still playing. */
      }
      const started = Date.now();
      while (busyRef.current && Date.now() - started < 5000) {
        await new Promise((resolve) => setTimeout(resolve, 40));
      }
      if (busyRef.current) {
        setBanner("The previous turn is still finishing.");
        return;
      }
    }
    if (pollRef.current != null) window.clearInterval(pollRef.current);
    const repliesBefore = savedRepliesRef.current;
    acceptStreamRef.current = true;
    setDraft("");
    setBusy(true);
    setBanner(null);
    setMessages((current) => [
      ...current,
      { id: crypto.randomUUID(), role: "user", content: trimmed, channel, steps: [], tools: [], notices: [], escalated: false, escalationReason: null },
      { id: crypto.randomUUID(), role: "assistant", content: "", channel, steps: [], tools: [], notices: [], escalated: false, escalationReason: null },
    ]);
    try {
      await sendTurn(id, trimmed, channel);
      let polls = 0;
      pollRef.current = window.setInterval(() => {
        polls += 1;
        void loadSession(id).then((next) => {
          if (!next || sessionRef.current !== id) return;
          const replies = (next.messages ?? []).filter((message) => message.role === "assistant");
          if (replies.length <= repliesBefore) {
            if (polls < 40) return;
            if (pollRef.current != null) window.clearInterval(pollRef.current);
            pollRef.current = null;
            setBusy(false);
            setBanner("The reply is taking too long. Send it again.");
            return;
          }
          const reply = replies[replies.length - 1]?.content ?? "";
          if (!reply) return;
          if (pollRef.current != null) window.clearInterval(pollRef.current);
          pollRef.current = null;
          savedRepliesRef.current = replies.length;
          acceptStreamRef.current = false;
          setSession(next);
          setMessages((current) => updateAssistant(current, (message) => {
            const replay = message.content.length > 0 && !reply.startsWith(message.content);
            if (!message.content && voiceOnRef.current && !muteRef.current) voiceRef.current?.push(reply);
            return {
              ...message,
              content: reply,
              steps: replay ? [] : message.steps,
              tools: replay ? [] : message.tools,
            };
          }));
          setBusy(false);
          setBanner(null);
        }).catch(() => undefined);
      }, 700);
    } catch {
      if (pollRef.current != null) window.clearInterval(pollRef.current);
      pollRef.current = null;
      setBusy(false);
      setMessages((current) => updateAssistant(current, (message) => ({
        ...message,
        content: message.content || "That message did not send. Try it again.",
      })));
    }
  }

  const latest = traces[traces.length - 1];

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <div className="mark" aria-hidden="true">N</div>
          <div>
            <h1>Northstar Support</h1>
            <p>{sessionLine(session, messages)}</p>
          </div>
        </div>
        <div className="top-actions">
          <span className="session-chip" title={sessionId ?? ""}>
            {sessionId ? `Session ${sessionId.slice(0, 8)}` : "Connecting"}
          </span>
          <button className="ghost" type="button" onClick={() => setDrawerOpen((open) => !open)} aria-expanded={drawerOpen}>
            {drawerOpen ? "Hide trace" : "Show trace"}
          </button>
          <button className="primary" type="button" onClick={() => void startFresh()}>New session</button>
        </div>
      </header>
      <div className={drawerOpen ? "workspace" : "workspace drawer-closed"}>
        <section className="chat">
          <div className="transcript">
            {messages.length === 0 ? (
              <div className="empty">
                <h2>How can we help?</h2>
                <p>Ask a policy question or an account change. Steps and tool calls appear while the reply is written.</p>
                <div className="suggestions">
                  {SUGGESTIONS.map((prompt) => (
                    <button key={prompt} type="button" onClick={() => void submit(prompt)} disabled={!sessionId || busy}>
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="thread">
                {messages.map((message) => (
                  <article key={message.id} className={`message ${message.role}`}>
                    {message.role === "assistant" && (message.steps.length > 0 || message.tools.length > 0 || message.notices.length > 0) && (
                      <div className="activity" aria-live="polite">
                        {message.steps.map((step) => (
                          <div className="step" key={step.name}>
                            <span className={`dot ${step.status}`} />
                            <span>{step.label}</span>
                            <span>{statusLabel(step.status)}</span>
                          </div>
                        ))}
                        {message.tools.map((tool) => (
                          <div className="tool" key={tool.name}>
                            <span className={`dot ${tool.status}`} />
                            <span>{TOOL_LABELS[tool.name] ?? tool.name}</span>
                            <span>{statusLabel(tool.status)}{tool.latencyMs != null ? ` · ${tool.latencyMs} ms` : ""}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {(message.role === "user" || message.content || (busy && message.id === messages[messages.length - 1]?.id)) && (
                      <div className={message.content ? "bubble" : "bubble pending"}>
                        {message.role === "user" && message.channel === "voice" && <span className="channel">Voice</span>}
                        {message.content || "Writing a reply…"}
                      </div>
                    )}
                    {message.notices.filter((notice) => notice.message !== message.content).map((notice) => (
                      <div className={`notice ${notice.kind}`} key={notice.message}>
                        <span>{notice.message}</span>
                      </div>
                    ))}
                    {message.notices.some((notice) => notice.offer === "specialist") && (
                      <div className="notice rate_limit">
                        <button type="button" onClick={() => void submit("Please connect me with a specialist", message.channel)}>
                          Hand this to a specialist
                        </button>
                      </div>
                    )}
                    {message.escalated && <div className="notice escalate">Escalated · {escalationLabel(message.escalationReason)}</div>}
                  </article>
                ))}
                <div ref={bottomRef} />
              </div>
            )}
          </div>
          <div className="composer-wrap">
            {banner && <div className="banner" role="alert">{banner}</div>}
            {voiceOn && (
              <div className="voice-panel">
                <Waveform analyser={voicePhase === "speaking" ? meters.output : meters.input} active />
                <div className="voice-meta">
                  <p aria-live="polite">{caption || (voicePhase === "speaking" ? "Speaking" : "Listening")}</p>
                  {voicePhase === "speaking" && (
                    <button
                      className="stop"
                      type="button"
                      onClick={() => {
                        if (busyRef.current) muteRef.current = true;
                        voiceRef.current?.haltSpeech();
                      }}
                    >
                      Stop speaking
                    </button>
                  )}
                </div>
              </div>
            )}
            <form
              className="composer"
              onSubmit={(event) => {
                event.preventDefault();
                void submit(draft, "chat");
              }}
            >
              <button className="voice-toggle" type="button" aria-pressed={voiceOn} onClick={() => void toggleVoice()}>
                {voiceStarting ? "Starting" : voiceOn ? "Voice on" : "Voice"}
              </button>
              <textarea
                value={draft}
                placeholder={voiceOn ? "Speak, or type in this same session" : "Ask about a plan, invoice, or account change"}
                rows={2}
                aria-label="Message"
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.shiftKey) {
                    event.preventDefault();
                    void submit(draft, "chat");
                  }
                }}
              />
              <button className="send" type="submit" disabled={!sessionId || !draft.trim()}>Send</button>
            </form>
          </div>
        </section>
        {drawerOpen && (
          <aside className="drawer" aria-label="Observability">
            <h2>Observability</h2>
            <p className="drawer-lead">Latency, token counts, and estimated cost for this session. Scores stay out of the transcript.</p>
            <div className="account">
              <div><span>Identity</span><strong>{session?.identity_status ?? "unverified"}</strong></div>
              <div><span>Plan</span><strong>{session?.subscription_tier ?? "—"}</strong></div>
              <div><span>Contract</span><strong>{session?.contract_status ?? "—"}</strong></div>
              <div><span>Turns</span><strong>{traces.length}</strong></div>
            </div>
            {latest && (
              <div className="metrics">
                <div className="metric">
                  <span>Tokens</span>
                  <strong>{latest.usage.input_tokens} in · {latest.usage.output_tokens} out</strong>
                </div>
                <div className="metric">
                  <span>Estimated cost</span>
                  <strong>{formatCost(latest.cost_usd)}</strong>
                </div>
              </div>
            )}
            {traces.length === 0 && <p className="drawer-lead">A trace appears after the first reply.</p>}
            {[...traces].reverse().map((trace, index) => (
              <article className="trace" key={trace.trace_id}>
                <h3>Turn {traces.length - index}</h3>
                {trace.summary && <p>{trace.summary}</p>}
                {trace.steps.map((step) => (
                  <div className="row" key={`${trace.trace_id}-${step.name}`}>
                    <span>{step.name}</span>
                    <span>{step.status}</span>
                    <strong>{step.latency_ms} ms</strong>
                  </div>
                ))}
                {trace.tools.map((tool) => (
                  <div className="row" key={`${trace.trace_id}-tool-${tool.name}`}>
                    <span>{tool.name}</span>
                    <span>{tool.status}</span>
                    <strong>{tool.latency_ms == null ? "—" : `${tool.latency_ms} ms`}</strong>
                  </div>
                ))}
                <p className="estimate">
                  {trace.usage.input_tokens + trace.usage.output_tokens} tokens · {formatCost(trace.cost_usd)} <em>estimate</em>
                  {trace.error ? ` · ${trace.error.type}` : ""}
                </p>
                {trace.packet && (
                  <p className="estimate">Escalation · {String(trace.packet.reason ?? "handoff")}</p>
                )}
              </article>
            ))}
          </aside>
        )}
      </div>
    </div>
  );
}

function toMessages(stored: { role: string; content: string; channel?: string }[]): ChatMessage[] {
  return stored
    .filter((message) => message.role === "user" || message.role === "assistant")
    .map((message) => ({
      id: crypto.randomUUID(),
      role: message.role as "user" | "assistant",
      content: message.content,
      channel: message.channel === "voice" ? "voice" : "chat",
      steps: [],
      tools: [],
      notices: [],
      escalated: false,
      escalationReason: null,
    }));
}

function sessionLine(session: StoredSession | null, messages: ChatMessage[]): string {
  const memory = session?.identity_status === "verified"
    ? `${session.subscription_tier ?? "Verified"} account remembered`
    : "One session for typed and spoken messages";
  const channels = new Set(messages.map((message) => message.channel));
  const mixed = session?.channel === "mixed" || (channels.has("chat") && channels.has("voice"));
  return mixed ? `${memory} · chat and voice` : memory;
}

function escalationLabel(reason: string | null): string {
  if (reason === "low_confidence") return "low confidence";
  if (reason === "tool_unavailable") return "tool unavailable";
  if (reason === "policy_conflict") return "policy conflict";
  if (reason === "out_of_scope") return "out of scope";
  if (reason === "identity_failed") return "identity failed";
  if (reason === "customer_requested") return "you asked";
  return "specialist";
}

function updateAssistant(messages: ChatMessage[], change: (message: ChatMessage) => ChatMessage): ChatMessage[] {
  const index = [...messages].reverse().findIndex((message) => message.role === "assistant");
  if (index === -1) return messages;
  const target = messages.length - 1 - index;
  return messages.map((message, position) => (position === target ? change(message) : message));
}

function upsertStep(steps: StepRow[], event: { name: string; label: string; status: string }): StepRow[] {
  const next = steps.filter((step) => step.name !== event.name);
  return [...next, { name: event.name, label: event.label, status: event.status }];
}

function upsertTool(tools: ToolRow[], event: { name: string; status: string; latency_ms: number | null; gate?: string }): ToolRow[] {
  const next = tools.filter((tool) => tool.name !== event.name);
  return [...next, { name: event.name, status: event.status, latencyMs: event.latency_ms, gate: event.gate }];
}

function statusLabel(status: string): string {
  if (status === "started") return "In progress";
  if (status === "completed" || status === "succeeded" || status === "pass") return "Done";
  if (status === "failed" || status === "fail") return "Failed";
  if (status === "skipped") return "Skipped";
  return status;
}

function formatCost(cost: number | null): string {
  if (cost == null) return "Estimate unavailable";
  return `$${cost.toFixed(6)}`;
}
