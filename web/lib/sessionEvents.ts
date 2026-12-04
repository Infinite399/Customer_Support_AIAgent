/**
 * How the Next.js client consumes the support stream.
 *
 * const sessionId = await createSession();
 * const close = subscribe(sessionId, (event) => {
 *   if (event.type === "step" || event.type === "tool") showProgress(event);
 *   if (event.type === "token") appendReply(event.text);
 *   if (event.type === "trace") showDrawer(event); // latency, tokens, cost, summary
 *   if (event.type === "error") showFallback(event.message);
 *   if (event.type === "done") close();
 * });
 * await sendTurn(sessionId, "Can I add seats on Pro?", "chat");
 */

const apiBase = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000").replace(/\/$/, "");

export type StepEvent = { type: "step"; name: string; label: string; status: string };
export type TokenEvent = { type: "token"; text: string };
export type ToolEvent = { type: "tool"; name: string; status: string; latency_ms: number | null; gate?: string };
export type TraceEvent = {
  type: "trace";
  trace_id: string;
  session_id: string;
  turn_id: string;
  steps: { name: string; latency_ms: number; status: string }[];
  tools: { name: string; status: string; latency_ms: number | null }[];
  usage: { input_tokens: number; output_tokens: number; model: string };
  cost_usd: number | null;
  cost_label: "estimate";
  summary: string;
  retrieval: { query?: string; top_score?: number | null; passage_ids?: string[]; gate?: string } | null;
  error: { type: string; retry_count: number } | null;
};
export type EscalationEvent = { type: "escalation"; packet: Record<string, unknown> };
export type ErrorEvent = { type: "error"; errorType: string; message: string; retry_count?: number; offer?: "specialist" };
export type DoneEvent = { type: "done"; turn_id: string; interrupted: boolean };
export type AudioEvent = { type: "audio"; turn_id?: string; url?: string };

export type AgentEvent = StepEvent | TokenEvent | ToolEvent | TraceEvent | EscalationEvent | ErrorEvent | DoneEvent | AudioEvent;

const eventNames = ["step", "token", "tool", "trace", "escalation", "error", "done", "audio"] as const;

export type StoredMessage = {
  role: string;
  content: string;
  channel?: string;
  interrupted?: boolean;
};

export type StoredSession = {
  session_id: string;
  channel?: string | null;
  identity_status?: string | null;
  subscription_tier?: string | null;
  contract_status?: string | null;
  summary?: string;
  messages?: StoredMessage[];
};

export async function loadSession(sessionId: string): Promise<StoredSession | null> {
  const response = await fetch(`${apiBase}/sessions/${sessionId}`);
  if (response.status === 404) {
    return null;
  }
  if (!response.ok) {
    throw new Error("Could not load the session");
  }
  return (await response.json()) as StoredSession;
}

export async function createSession(): Promise<string> {
  const response = await fetch(`${apiBase}/sessions`, { method: "POST" });
  if (!response.ok) {
    throw new Error("Could not start a session");
  }
  const body = (await response.json()) as { session_id: string };
  return body.session_id;
}

export async function interruptTurn(sessionId: string): Promise<boolean> {
  const response = await fetch(`${apiBase}/sessions/${sessionId}/interrupt`, { method: "POST" });
  if (!response.ok) {
    throw new Error("Could not interrupt the turn");
  }
  const body = (await response.json()) as { cancelled: boolean };
  return body.cancelled;
}

export type VoicePath = { stt: "browser"; tts: "browser" | "openai" };

export async function voicePath(): Promise<VoicePath> {
  const response = await fetch(`${apiBase}/voice`);
  if (!response.ok) {
    return { stt: "browser", tts: "browser" };
  }
  return (await response.json()) as VoicePath;
}

export function ttsUrl(): string {
  return `${apiBase}/tts`;
}

export async function sendTurn(sessionId: string, text: string, channel: "chat" | "voice" = "chat"): Promise<string> {
  const response = await fetch(`${apiBase}/sessions/${sessionId}/turns`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ text, channel }),
  });
  if (!response.ok) {
    throw new Error("Could not send the turn");
  }
  const body = (await response.json()) as { turn_id: string };
  return body.turn_id;
}

/** Opens the session SSE stream. Call the returned function to close it. */
export function subscribe(sessionId: string, onEvent: (event: AgentEvent) => void): () => void {
  const source = new EventSource(`${apiBase}/sessions/${sessionId}/events`);
  for (const name of eventNames) {
    source.addEventListener(name, (message) => {
      const data = JSON.parse((message as MessageEvent<string>).data) as Record<string, unknown>;
      onEvent(toEvent(name, data));
    });
  }
  return () => source.close();
}

function toEvent(name: (typeof eventNames)[number], data: Record<string, unknown>): AgentEvent {
  if (name === "error") {
    return {
      type: "error",
      errorType: String(data.type ?? "error"),
      message: String(data.message ?? ""),
      retry_count: typeof data.retry_count === "number" ? data.retry_count : undefined,
      offer: data.offer === "specialist" ? "specialist" : undefined,
    };
  }
  return { type: name, ...data } as AgentEvent;
}
