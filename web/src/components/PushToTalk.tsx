"use client";

/**
 * Task 67: ask the case question by voice. Hold the button (or click to start and again to stop, at most 15 s);
 * the recording is turned into a 16 kHz wav in the browser and posted (base64, in JSON, with the bearer token) to
 * `POST /cases/{id}/ask/audio`; the server transcribes it with Gradium and asks it like a typed question. When the
 * microphone is refused or missing, the button says so and the typed question box stays the way to ask.
 */
import { useRef, useState } from "react";
import type { Backend } from "@/data/backend";
import type { CaseAnswer } from "@/domain/briefing";
import { encodeWav, toBase64 } from "@/domain/voice";

const MAX_MS = 15_000;
const RATE = 16_000;

async function toWav16k(blob: Blob): Promise<Uint8Array> {
  const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
  const ctx = new Ctx();
  try {
    const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
    const frames = Math.ceil(decoded.duration * RATE);
    const offline = new OfflineAudioContext(1, Math.max(1, frames), RATE);
    const src = offline.createBufferSource();
    src.buffer = decoded;
    src.connect(offline.destination);
    src.start();
    const rendered = await offline.startRendering();
    return encodeWav(rendered.getChannelData(0), RATE);
  } finally {
    void ctx.close();
  }
}

export function PushToTalk({
  backend,
  hypothesisId,
  person,
  onAnswer,
}: {
  backend: Backend;
  hypothesisId: string;
  person?: string | null;
  onAnswer: (answer: CaseAnswer, transcript: string) => void;
}) {
  const recorder = useRef<MediaRecorder | null>(null);
  const timer = useRef<number | null>(null);
  const [state, setState] = useState<"idle" | "recording" | "sending" | "refused">("idle");
  const [note, setNote] = useState<string | null>(null);
  const [heard, setHeard] = useState<string | null>(null);

  if (!backend.askAudio) return null;
  const supported = typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== "undefined";

  const stop = () => {
    if (timer.current) window.clearTimeout(timer.current);
    if (recorder.current?.state === "recording") recorder.current.stop();
  };

  const start = async () => {
    if (state === "recording") return stop();
    if (state !== "idle") return;
    setNote(null);
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      setState("refused");
      setNote("Microphone not available: type the question instead.");
      return;
    }
    const chunks: Blob[] = [];
    const rec = new MediaRecorder(stream);
    recorder.current = rec;
    rec.ondataavailable = (e) => e.data.size && chunks.push(e.data);
    rec.onstop = async () => {
      stream.getTracks().forEach((t) => t.stop());
      setState("sending");
      try {
        const wav = await toWav16k(new Blob(chunks, { type: rec.mimeType }));
        const result = await backend.askAudio!(hypothesisId, toBase64(wav), "audio/wav", person);
        if (result.answer) {
          onAnswer(result.answer, result.transcript);
          const text = result.answer.decision_refused
            ? (result.answer.note ?? "")
            : result.answer.answer.map((s) => s.text).join(" ");
          setHeard(text.slice(0, 400) || null);
        }
        else setNote(result.note ?? "Nothing was heard: type the question instead.");
      } catch (e) {
        setNote(`${e instanceof Error ? e.message : String(e)} Type the question instead.`);
      } finally {
        setState("idle");
      }
    };
    rec.start();
    setState("recording");
    timer.current = window.setTimeout(stop, MAX_MS);
  };

  return (
    <span className="flex items-center gap-2">
      <button
        type="button"
        data-testid="push-to-talk"
        onClick={start}
        disabled={!supported || state === "sending" || state === "refused"}
        aria-pressed={state === "recording"}
        title={supported ? "Ask by voice (click, speak, click again; voice by Gradium)" : "No microphone in this browser"}
        className={`rounded border px-3 py-1 text-sm font-semibold disabled:opacity-50 ${
          state === "recording" ? "border-red bg-red text-on-red" : "border-line2"
        }`}
      >
        {state === "recording" ? "■ Stop" : state === "sending" ? "Listening…" : "🎙 Speak"}
      </button>
      {heard && backend.sayAudio && (
        <button
          type="button"
          className="text-xs underline"
          onClick={async () => {
            try {
              const a = new Audio(URL.createObjectURL(await backend.sayAudio!(heard, true)));
              a.onended = () => URL.revokeObjectURL(a.src);
              await a.play();
            } catch (e) {
              setNote(e instanceof Error ? e.message : String(e));
            }
          }}
        >
          ▶ Hear the answer
        </button>
      )}
      {note && (
        <span className="text-xs text-ink3" role="status">
          {note}
        </span>
      )}
    </span>
  );
}
