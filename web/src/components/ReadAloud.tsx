"use client";

/**
 * Task 67: "Read aloud" in the briefing drawer: the case's facts (and the AI part, when the drawer has one, after
 * "AI briefing, not evidence") spoken by Gradium on the server. The audio is fetched with the bearer token
 * (fetch -> blob -> <audio>), so the token never appears in a URL. Play/pause and a progress bar; the reviewer
 * keeps reading the documents while listening.
 */
import { useEffect, useRef, useState } from "react";
import type { Backend } from "@/data/backend";
import type { BriefingAudioPart } from "@/domain/voice";

export function ReadAloud({
  backend,
  hypothesisId,
  person,
  part = "all",
}: {
  backend: Backend;
  hypothesisId: string;
  person?: string | null;
  part?: BriefingAudioPart;
}) {
  const audio = useRef<HTMLAudioElement | null>(null);
  const url = useRef<string | null>(null);
  const loadedFor = useRef<string | null>(null);
  const [state, setState] = useState<"idle" | "loading" | "playing" | "paused" | "error">("idle");
  const [error, setError] = useState<string | null>(null);
  const [progress, setProgress] = useState(0);
  const [duration, setDuration] = useState(0);

  useEffect(
    () => () => {
      audio.current?.pause();
      if (url.current) URL.revokeObjectURL(url.current);
    },
    [],
  );

  if (!backend.briefingAudio) return null;
  const key = `${hypothesisId}|${person ?? ""}|${part}`;

  const toggle = async () => {
    const el = audio.current;
    if (!el) return;
    if (state === "playing") {
      el.pause();
      return;
    }
    setError(null);
    try {
      if (loadedFor.current !== key) {
        setState("loading");
        const blob = await backend.briefingAudio!(hypothesisId, part, person);
        if (url.current) URL.revokeObjectURL(url.current);
        url.current = URL.createObjectURL(blob);
        el.src = url.current;
        loadedFor.current = key;
      }
      await el.play();
    } catch (e) {
      setState("error");
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  const fmt = (s: number) => (Number.isFinite(s) ? `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}` : "–");
  return (
    <div className="flex items-center gap-2 text-sm" data-testid="read-aloud">
      <button
        type="button"
        onClick={toggle}
        disabled={state === "loading"}
        aria-label={state === "playing" ? "Pause reading" : "Read the briefing aloud"}
        className="rounded border border-line2 bg-surface px-2 py-0.5 font-semibold text-ink hover:bg-surface2 disabled:opacity-50"
      >
        {state === "loading" ? "Preparing…" : state === "playing" ? "❚❚ Pause" : state === "paused" ? "▶ Resume" : "▶ Read aloud"}
      </button>
      <span className="inline-block h-1.5 w-28 overflow-hidden rounded bg-line" aria-hidden>
        <span
          className="block h-1.5 bg-accent"
          data-testid="read-aloud-progress"
          style={{ width: `${duration ? Math.min(100, (100 * progress) / duration) : 0}%` }}
        />
      </span>
      <span className="font-mono text-xs text-ink3">
        {fmt(progress)} / {duration ? fmt(duration) : "–"}
      </span>
      <span className="text-xs text-ink3">voice by Gradium</span>
      {error && (
        <span className="text-xs text-red" role="status">
          {error}
        </span>
      )}
      <audio
        ref={audio}
        data-testid="read-aloud-audio"
        preload="auto"
        onPlay={() => setState("playing")}
        onPause={() => setState((s) => (s === "playing" ? "paused" : s))}
        onEnded={() => {
          setState("idle");
          setProgress(0);
        }}
        onTimeUpdate={(e) => setProgress(e.currentTarget.currentTime)}
        onLoadedMetadata={(e) => setDuration(e.currentTarget.duration)}
        onDurationChange={(e) => setDuration(e.currentTarget.duration)}
        className="hidden"
      />
    </div>
  );
}
