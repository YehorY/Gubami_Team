"use client";

/**
 * Task 69: the desk's two sounds, synthesised with WebAudio (no audio files): a stamp's thump and a short
 * two-tone knock when a new file lands. Off unless the reviewer turned sound on (a user gesture).
 */
let ctx: AudioContext | null = null;

function audio(): AudioContext | null {
  try {
    ctx ??= new AudioContext();
    if (ctx.state === "suspended") void ctx.resume();
    return ctx;
  } catch {
    return null;
  }
}

/** Call from the click that turns sound on: browsers only start audio after a gesture. */
export function unlockAudio(): void {
  audio();
}

export function stampSound(): void {
  const a = audio();
  if (!a) return;
  const t = a.currentTime;
  // A low body: a sine falling fast.
  const body = a.createOscillator();
  const gain = a.createGain();
  body.type = "sine";
  body.frequency.setValueAtTime(140, t);
  body.frequency.exponentialRampToValueAtTime(48, t + 0.12);
  gain.gain.setValueAtTime(0.0001, t);
  gain.gain.exponentialRampToValueAtTime(0.9, t + 0.005);
  gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.22);
  body.connect(gain).connect(a.destination);
  body.start(t);
  body.stop(t + 0.25);
  // The rubber on paper: a short filtered noise burst.
  const length = Math.floor(a.sampleRate * 0.08);
  const buffer = a.createBuffer(1, length, a.sampleRate);
  const data = buffer.getChannelData(0);
  for (let i = 0; i < length; i++) data[i] = (Math.random() * 2 - 1) * (1 - i / length) ** 3;
  const noise = a.createBufferSource();
  const filter = a.createBiquadFilter();
  const ng = a.createGain();
  noise.buffer = buffer;
  filter.type = "lowpass";
  filter.frequency.value = 1800;
  ng.gain.value = 0.5;
  noise.connect(filter).connect(ng).connect(a.destination);
  noise.start(t);
}

export function knockSound(): void {
  const a = audio();
  if (!a) return;
  const t = a.currentTime;
  [0, 0.16].forEach((offset, i) => {
    const o = a.createOscillator();
    const g = a.createGain();
    o.type = "triangle";
    o.frequency.setValueAtTime(i ? 330 : 440, t + offset);
    g.gain.setValueAtTime(0.0001, t + offset);
    g.gain.exponentialRampToValueAtTime(0.25, t + offset + 0.01);
    g.gain.exponentialRampToValueAtTime(0.0001, t + offset + 0.14);
    o.connect(g).connect(a.destination);
    o.start(t + offset);
    o.stop(t + offset + 0.16);
  });
}

/** Plays a fetched clip (the Gradium voice); resolves when it ends or fails. */
export async function playBlob(blob: Blob): Promise<void> {
  const url = URL.createObjectURL(blob);
  try {
    const el = new Audio(url);
    await new Promise<void>((resolve) => {
      el.onended = () => resolve();
      el.onerror = () => resolve();
      el.play().catch(() => resolve());
    });
  } finally {
    URL.revokeObjectURL(url);
  }
}
