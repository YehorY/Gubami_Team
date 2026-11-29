/**
 * Task 67: voice by Gradium (API_CONTRACT.md, "Additions (task 67)"). The server speaks; the browser only plays
 * audio it fetched with the bearer token (fetch -> blob -> <audio>), so the token never appears in a URL and the
 * Gradium key never reaches the browser.
 *
 * `AnnounceQueue` is the announcer's memory: every new human alert (and every new spoken line of the operating
 * agent) is announced once, one at a time, never again after a reload (the announced ids live in sessionStorage).
 */

export type BriefingAudioPart = "facts" | "ai" | "all";

export interface SaidLine {
  say_id: string;
  at: string;
  text: string;
}

export interface AnnounceItem {
  kind: "alert" | "say";
  id: string;
  /** The agent's own words (kind "say"), replayed from the server's cache. */
  text?: string;
}

export interface KeyValueStore {
  get(key: string): string | null;
  set(key: string, value: string): void;
}

export const ANNOUNCE_KEY = "auditclue.voice.announced";
export const ANNOUNCE_ON_KEY = "auditclue.voice.announce";
const MAX_REMEMBERED = 500;

/** sessionStorage, or nothing when the browser refuses it (the queue then forgets on reload). */
export function sessionStore(): KeyValueStore {
  return {
    get(key) {
      try {
        return window.sessionStorage.getItem(key);
      } catch {
        return null;
      }
    },
    set(key, value) {
      try {
        window.sessionStorage.setItem(key, value);
      } catch {
        // storage unavailable: nothing is remembered
      }
    },
  };
}

export function memoryStore(): KeyValueStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return { data, get: (k) => data.get(k) ?? null, set: (k, v) => void data.set(k, v) };
}

export class AnnounceQueue {
  private seen: string[];
  private queue: AnnounceItem[] = [];

  constructor(
    private store: KeyValueStore,
    private key: string = ANNOUNCE_KEY,
  ) {
    let parsed: unknown = [];
    try {
      parsed = JSON.parse(store.get(key) ?? "[]");
    } catch {
      parsed = [];
    }
    this.seen = Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === "string") : [];
  }

  has(id: string): boolean {
    return this.seen.includes(id) || this.queue.some((q) => q.id === id);
  }

  /** Mark ids as announced without announcing them (what was already open when the toggle was switched on). */
  baseline(ids: string[]): void {
    for (const id of ids) if (!this.seen.includes(id)) this.seen.push(id);
    this.save();
  }

  /** Queue every item not announced and not queued yet; returns the ones added (in order). */
  offer(items: AnnounceItem[]): AnnounceItem[] {
    const added: AnnounceItem[] = [];
    for (const item of items) {
      if (!item.id || this.has(item.id)) continue;
      this.queue.push(item);
      added.push(item);
    }
    return added;
  }

  /** The next item to play, marked announced at once (so a reload never repeats it, even mid-play). */
  next(): AnnounceItem | null {
    const item = this.queue.shift() ?? null;
    if (item) {
      this.seen.push(item.id);
      this.save();
    }
    return item;
  }

  /** Put an item back at the head (playback was blocked, e.g. autoplay after a reload). */
  retry(item: AnnounceItem): void {
    this.seen = this.seen.filter((id) => id !== item.id);
    this.queue.unshift(item);
    this.save();
  }

  get pending(): number {
    return this.queue.length;
  }

  private save(): void {
    if (this.seen.length > MAX_REMEMBERED) this.seen = this.seen.slice(-MAX_REMEMBERED);
    this.store.set(this.key, JSON.stringify(this.seen));
  }
}

/** A short silent wav (16-bit mono), for the mock backend so the players can be tried offline. */
export function silentWav(seconds = 1.5, rate = 8000): Blob {
  const samples = Math.round(seconds * rate);
  const buffer = new ArrayBuffer(44 + samples * 2);
  const v = new DataView(buffer);
  const text = (at: number, s: string) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  v.setUint32(4, 36 + samples * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  text(36, "data");
  v.setUint32(40, samples * 2, true);
  return new Blob([buffer], { type: "audio/wav" });
}

/** 16-bit mono PCM wav of float samples (the push-to-talk recording, resampled), for Gradium speech-to-text. */
export function encodeWav(samples: Float32Array, rate: number): Uint8Array {
  const buffer = new ArrayBuffer(44 + samples.length * 2);
  const v = new DataView(buffer);
  const text = (at: number, s: string) => [...s].forEach((c, i) => v.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF");
  v.setUint32(4, 36 + samples.length * 2, true);
  text(8, "WAVE");
  text(12, "fmt ");
  v.setUint32(16, 16, true);
  v.setUint16(20, 1, true);
  v.setUint16(22, 1, true);
  v.setUint32(24, rate, true);
  v.setUint32(28, rate * 2, true);
  v.setUint16(32, 2, true);
  v.setUint16(34, 16, true);
  text(36, "data");
  v.setUint32(40, samples.length * 2, true);
  for (let i = 0; i < samples.length; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    v.setInt16(44 + i * 2, s < 0 ? s * 0x8000 : s * 0x7fff, true);
  }
  return new Uint8Array(buffer);
}

export function toBase64(bytes: Uint8Array): string {
  let out = "";
  for (let i = 0; i < bytes.length; i += 0x8000) out += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(out);
}
