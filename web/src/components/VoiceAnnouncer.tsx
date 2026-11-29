"use client";

/**
 * Task 67: "Announce new alerts" (off by default; the choice is remembered in this tab's sessionStorage). When on,
 * each NEW open human alert is spoken once in one sentence ("Cyrus C. Halworth is ready for your review. ..."),
 * and so is each new spoken line of the operating agent (`say`). One at a time, never overlapping, never again
 * after a reload (the announced ids are remembered). Switching it on is a click, which also satisfies the browser's
 * autoplay rule; what was already open at that moment is not read out. Voice by Gradium, on the server.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import type { Backend } from "@/data/backend";
import type { Snapshot } from "@/domain/contract";
import { openAlerts, type OperatorStatus } from "@/domain/operator";
import { ANNOUNCE_ON_KEY, AnnounceQueue, sessionStore, type AnnounceItem } from "@/domain/voice";

const SAID_POLL_MS = 10_000;

export function VoiceAnnouncer({
  backend,
  snapshot,
  status,
}: {
  backend: Backend;
  snapshot: Snapshot;
  status: OperatorStatus | null;
}) {
  const store = useRef(sessionStore());
  const queue = useRef<AnnounceQueue | null>(null);
  const audio = useRef<HTMLAudioElement | null>(null);
  const busy = useRef(false);
  const [on, setOn] = useState(false);
  const [speaking, setSpeaking] = useState<string | null>(null);
  const [blocked, setBlocked] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const getQueue = useCallback((): AnnounceQueue => {
    if (queue.current === null) queue.current = new AnnounceQueue(store.current);
    return queue.current;
  }, []);

  const humanIds = openAlerts(snapshot, status)
    .filter((a) => a.who === "human")
    .map((a) => a.alert_id);
  const idsKey = humanIds.join(",");

  const fetchAudio = useCallback(
    (item: AnnounceItem): Promise<Blob> =>
      item.kind === "alert" ? backend.alertAudio!(item.id) : backend.sayAudio!(item.text ?? "", true),
    [backend],
  );

  const pump = useCallback(async () => {
    const q = getQueue();
    const el = audio.current;
    if (!el || busy.current) return;
    busy.current = true;
    try {
      for (let item = q.next(); item; item = q.next()) {
        let url: string | null = null;
        try {
          setSpeaking(item.kind === "alert" ? "a new alert" : "the agent");
          url = URL.createObjectURL(await fetchAudio(item));
          el.src = url;
          await el.play();
          await new Promise<void>((resolve) => {
            el.onended = () => resolve();
            el.onerror = () => resolve();
          });
          setError(null);
        } catch (e) {
          if (e instanceof DOMException && e.name === "NotAllowedError") {
            q.retry(item); // autoplay refused (after a reload): wait for a click
            setBlocked(true);
            return;
          }
          setError(e instanceof Error ? e.message : String(e)); // e.g. 503 voice_unavailable: skip this one
        } finally {
          if (url) URL.revokeObjectURL(url);
        }
      }
    } finally {
      busy.current = false;
      setSpeaking(null);
    }
  }, [fetchAudio, getQueue]);

  // remembered choice
  useEffect(() => {
    if (store.current.get(ANNOUNCE_ON_KEY) === "1") setOn(true);
  }, []);

  // new human alerts
  useEffect(() => {
    if (!on) return;
    const added = getQueue().offer(humanIds.map((id) => ({ kind: "alert" as const, id })));
    if (added.length) void pump();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- idsKey stands for humanIds
  }, [on, idsKey, pump, getQueue]);

  // the agent's spoken lines
  useEffect(() => {
    if (!on || !backend.voiceSaid) return;
    let alive = true;
    const poll = async () => {
      try {
        const { said } = await backend.voiceSaid!();
        if (!alive) return;
        const added = getQueue().offer(said.map((s) => ({ kind: "say" as const, id: s.say_id, text: s.text })));
        if (added.length) void pump();
      } catch {
        // the announcer never breaks the board
      }
    };
    void poll();
    const t = window.setInterval(poll, SAID_POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, [on, backend, pump, getQueue]);

  if (!backend.alertAudio) return null;

  const toggle = async () => {
    const next = !on;
    store.current.set(ANNOUNCE_ON_KEY, next ? "1" : "0");
    if (next) {
      getQueue().baseline(humanIds); // what is open now is on screen already
      try {
        const said = backend.voiceSaid ? (await backend.voiceSaid()).said : [];
        getQueue().baseline(said.map((s) => s.say_id));
      } catch {
        // no spoken lines known
      }
    } else {
      audio.current?.pause();
    }
    setOn(next);
    setBlocked(false);
  };

  const resume = () => {
    setBlocked(false);
    void pump();
  };

  return (
    <div data-testid="voice-announcer" className="flex items-center justify-end gap-2 px-4 py-0.5 text-sm">
      <button
        type="button"
        data-testid="announce-toggle"
        aria-pressed={on}
        onClick={toggle}
        className={`rounded border px-2 py-0.5 ${on ? "border-accent bg-surface2 font-semibold text-ink" : "border-line text-ink2"}`}
        title="Speak each new alert for you once (voice by Gradium)"
      >
        {on ? "🔊 Announcing new alerts" : "🔈 Announce new alerts"}
      </button>
      {blocked && (
        <button type="button" onClick={resume} className="rounded border border-amber px-2 py-0.5 text-ink">
          ▶ Play the waiting announcement
        </button>
      )}
      {speaking && <span className="text-ink2">speaking: {speaking}…</span>}
      {error && <span className="text-xs text-red">{error}</span>}
      <span className="text-xs text-ink3">voice by Gradium</span>
      <audio ref={audio} data-testid="announcer-audio" className="hidden" />
    </div>
  );
}
