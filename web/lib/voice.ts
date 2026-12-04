/**
 * Voice uses the browser speech recognizer and posts text on the same turn API.
 * Playback is sentence-by-sentence so it can be cancelled mid-reply.
 * Both waveforms are AnalyserNodes. Browser speech has no audio tap, so the
 * listening meter is a silent tone shaped to the utterance. Hosted /tts audio,
 * when TTS_MODEL is set, plays through that same analyser.
 */

import { ttsUrl, voicePath } from "@/lib/sessionEvents";

export type VoicePhase = "listening" | "speaking";

type SpeechResultEvent = {
  resultIndex: number;
  results: ArrayLike<{ isFinal: boolean; 0: { transcript: string } }>;
};

type Recognition = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechResultEvent) => void) | null;
  onerror: ((event: { error: string }) => void) | null;
  onend: (() => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type RecognitionCtor = new () => Recognition;

export type VoiceEngineHandlers = {
  onPhase: (phase: VoicePhase) => void;
  onCaption: (text: string) => void;
  onUtterance: (text: string) => void;
  onError: (message: string) => void;
  onMeters: (input: AnalyserNode | null, output: AnalyserNode | null) => void;
};

export class VoiceEngine {
  private handlers: VoiceEngineHandlers;
  private recognition: Recognition | null = null;
  private listening = false;
  private mic: MediaStream | null = null;
  private context: AudioContext | null = null;
  private output: AnalyserNode | null = null;
  private shape: GainNode | null = null;
  private playSource: AudioBufferSourceNode | null = null;
  private queue: string[] = [];
  private pending = "";
  private speaking = false;
  private spoken = "";
  private lastSent = "";
  private tts: "browser" | "openai" = "browser";
  private generation = 0;
  private blocked = false;

  constructor(handlers: VoiceEngineHandlers) {
    this.handlers = handlers;
  }

  static supported(): boolean {
    return recognitionCtor() !== null && typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;
  }

  async start(): Promise<void> {
    const Ctor = recognitionCtor();
    if (!Ctor || !navigator.mediaDevices?.getUserMedia) {
      throw new Error("Voice needs Chrome, or another browser with the Web Speech API.");
    }
    this.listening = true;
    this.generation += 1;
    const path = await voicePath().catch(() => ({ stt: "browser" as const, tts: "browser" as const }));
    this.tts = path.tts;
    await this.openMic();
    const recognition = new Ctor();
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = "en-US";
    recognition.onresult = (event) => this.onResult(event);
    recognition.onerror = (event) => {
      if (event.error === "aborted" || event.error === "no-speech") return;
      if (event.error === "not-allowed") this.blocked = true;
      this.handlers.onError(event.error === "not-allowed" ? "Microphone permission is blocked." : "Speech recognition stopped.");
    };
    recognition.onend = () => {
      if (!this.listening || this.blocked) return;
      try {
        recognition.start();
      } catch {
        /* Chrome can still be starting. */
      }
    };
    this.recognition = recognition;
    recognition.start();
    this.handlers.onPhase("listening");
    this.handlers.onCaption("Listening");
  }

  stop(): void {
    this.listening = false;
    this.haltSpeech();
    try {
      this.recognition?.abort();
    } catch {
      this.recognition?.stop();
    }
    this.recognition = null;
    this.mic?.getTracks().forEach((track) => track.stop());
    this.mic = null;
    void this.context?.close();
    this.context = null;
    this.output = null;
    this.handlers.onMeters(null, null);
    this.handlers.onCaption("");
  }

  push(token: string): void {
    if (!this.listening) return;
    this.pending += token;
    const split = takeSentences(this.pending);
    this.pending = split.rest;
    for (const sentence of split.ready) this.enqueue(sentence);
  }

  flush(): void {
    if (!this.listening) return;
    const rest = textForSpeech(this.pending).trim();
    this.pending = "";
    if (rest) this.enqueue(rest);
  }

  haltSpeech(): void {
    this.generation += 1;
    this.queue = [];
    this.pending = "";
    this.speaking = false;
    this.spoken = "";
    window.speechSynthesis?.cancel();
    try {
      this.playSource?.stop();
    } catch {
      /* already ended */
    }
    this.playSource = null;
    if (this.shape) this.shape.gain.value = 0;
    if (this.listening) this.handlers.onPhase("listening");
  }

  private enqueue(sentence: string): void {
    const spoken = textForSpeech(sentence).trim();
    if (!spoken) return;
    this.queue.push(spoken);
    void this.drain();
  }

  private async drain(): Promise<void> {
    if (this.speaking) return;
    const next = this.queue.shift();
    if (!next) {
      if (this.listening) this.handlers.onPhase("listening");
      return;
    }
    this.speaking = true;
    this.spoken = `${this.spoken} ${next}`.trim();
    this.handlers.onPhase("speaking");
    const generation = this.generation;
    try {
      if (this.tts === "openai") {
        const played = await this.playHosted(next, generation);
        if (!played && generation === this.generation) await this.playBrowser(next, generation);
      } else {
        await this.playBrowser(next, generation);
      }
    } catch {
      if (generation === this.generation) await this.playBrowser(next, generation);
    }
    if (generation !== this.generation) return;
    this.speaking = false;
    void this.drain();
  }

  private async playHosted(text: string, generation: number): Promise<boolean> {
    const response = await fetch(ttsUrl(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text }),
    });
    if (response.status === 501) {
      this.tts = "browser";
      return false;
    }
    if (!response.ok || generation !== this.generation || !this.context) return true;
    const decoded = await this.context.decodeAudioData(await response.arrayBuffer());
    if (generation !== this.generation) return true;
    if (this.shape) this.shape.gain.value = 0;
    await new Promise<void>((resolve) => {
      const source = this.context!.createBufferSource();
      source.buffer = decoded;
      if (this.output) source.connect(this.output);
      else source.connect(this.context!.destination);
      this.playSource = source;
      source.onended = () => resolve();
      source.start();
    });
    return true;
  }

  private playBrowser(text: string, generation: number): Promise<void> {
    return new Promise((resolve) => {
      if (generation !== this.generation || typeof window.speechSynthesis === "undefined") {
        resolve();
        return;
      }
      const utterance = new SpeechSynthesisUtterance(text);
      utterance.lang = "en-US";
      const pulse = () => {
        if (generation !== this.generation || !this.shape || !this.context) return;
        const level = 0.2 + Math.abs(Math.sin(performance.now() / 150)) * 0.55;
        this.shape.gain.setTargetAtTime(level, this.context.currentTime, 0.04);
        if (this.speaking) requestAnimationFrame(pulse);
      };
      utterance.onstart = () => pulse();
      utterance.onend = () => {
        if (this.shape) this.shape.gain.value = 0;
        resolve();
      };
      utterance.onerror = () => resolve();
      window.speechSynthesis.speak(utterance);
    });
  }

  private onResult(event: SpeechResultEvent): void {
    let interim = "";
    let finalText = "";
    for (let index = event.resultIndex; index < event.results.length; index += 1) {
      const piece = event.results[index][0].transcript;
      if (event.results[index].isFinal) finalText += piece;
      else interim += piece;
    }
    const live = `${finalText} ${interim}`.trim();
    if (live) this.handlers.onCaption(live);
    if (!finalText.trim()) {
      if (this.speaking && interim.trim() && !isEcho(interim, this.spoken)) this.haltSpeech();
      return;
    }
    const said = finalText.trim();
    if (this.speaking && isEcho(said, this.spoken)) return;
    if (said === this.lastSent) return;
    this.lastSent = said;
    if (this.speaking) this.haltSpeech();
    this.handlers.onCaption(said);
    this.handlers.onUtterance(said);
  }

  private async openMic(): Promise<void> {
    this.mic = await navigator.mediaDevices.getUserMedia({ audio: true });
    const context = new AudioContext();
    this.context = context;
    const input = context.createAnalyser();
    input.fftSize = 256;
    context.createMediaStreamSource(this.mic).connect(input);
    const output = context.createAnalyser();
    output.fftSize = 256;
    const silent = context.createGain();
    silent.gain.value = 0;
    output.connect(silent);
    silent.connect(context.destination);
    const noiseData = context.createBuffer(1, context.sampleRate, context.sampleRate);
    const samples = noiseData.getChannelData(0);
    for (let index = 0; index < samples.length; index += 1) samples[index] = Math.random() * 2 - 1;
    const noise = context.createBufferSource();
    noise.buffer = noiseData;
    noise.loop = true;
    const shape = context.createGain();
    shape.gain.value = 0;
    noise.connect(shape);
    shape.connect(output);
    noise.start();
    this.output = output;
    this.shape = shape;
    this.handlers.onMeters(input, output);
    if (context.state === "suspended") await context.resume();
  }
}

export function textForSpeech(raw: string): string {
  const withoutMarkup = raw.replace(/[*_`#>]/g, "");
  const lines = withoutMarkup.split(/\n+/);
  let listItems = 0;
  const kept: string[] = [];
  for (const line of lines) {
    const item = line.match(/^\s*(?:[-*]|\d+[.)])\s+(.*)$/);
    if (item) {
      listItems += 1;
      if (listItems <= 3) kept.push(item[1]);
      continue;
    }
    kept.push(line);
  }
  return kept.join(" ").replace(/\s+/g, " ").trim();
}

export function takeSentences(buffer: string): { ready: string[]; rest: string } {
  const ready: string[] = [];
  let rest = buffer;
  let match = rest.match(/^([\s\S]+?[.!?])(?:\s+|$)/);
  while (match) {
    ready.push(match[1]);
    rest = rest.slice(match[0].length);
    match = rest.match(/^([\s\S]+?[.!?])(?:\s+|$)/);
  }
  return { ready, rest };
}

export function isEcho(heard: string, spoken: string): boolean {
  const said = normalize(heard);
  const played = normalize(spoken);
  if (!said || !played) return false;
  if (said.length < 12) return played.includes(said);
  return played.includes(said) || said.includes(played.slice(0, said.length));
}

function normalize(value: string): string {
  return value.toLowerCase().replace(/[^a-z0-9 ]/g, "").replace(/\s+/g, " ").trim();
}

function recognitionCtor(): RecognitionCtor | null {
  if (typeof window === "undefined") return null;
  const host = window as Window & { SpeechRecognition?: RecognitionCtor; webkitSpeechRecognition?: RecognitionCtor };
  return host.SpeechRecognition ?? host.webkitSpeechRecognition ?? null;
}
