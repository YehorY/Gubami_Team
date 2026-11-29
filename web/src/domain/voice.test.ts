import { describe, expect, it } from "vitest";
import { AnnounceQueue, encodeWav, memoryStore, silentWav, toBase64 } from "./voice";

describe("AnnounceQueue", () => {
  it("announces each new item once, in order, one at a time", () => {
    const q = new AnnounceQueue(memoryStore());
    expect(q.offer([{ kind: "alert", id: "A-1" }, { kind: "alert", id: "A-2" }]).map((i) => i.id)).toEqual(["A-1", "A-2"]);
    expect(q.offer([{ kind: "alert", id: "A-1" }])).toEqual([]); // already queued
    expect(q.next()?.id).toBe("A-1");
    expect(q.offer([{ kind: "alert", id: "A-1" }, { kind: "say", id: "S-1", text: "hi" }]).map((i) => i.id)).toEqual(["S-1"]);
    expect(q.next()?.id).toBe("A-2");
    expect(q.next()?.id).toBe("S-1");
    expect(q.next()).toBeNull();
  });

  it("never re-announces after a reload", () => {
    const store = memoryStore();
    const q = new AnnounceQueue(store);
    q.offer([{ kind: "alert", id: "A-1" }, { kind: "alert", id: "A-2" }]);
    q.next(); // A-1 started playing, then the page reloads
    const again = new AnnounceQueue(store);
    expect(again.offer([{ kind: "alert", id: "A-1" }, { kind: "alert", id: "A-2" }]).map((i) => i.id)).toEqual(["A-2"]);
  });

  it("baseline marks what was open when switched on as announced", () => {
    const store = memoryStore();
    const q = new AnnounceQueue(store);
    q.baseline(["A-1", "A-2"]);
    expect(q.offer([{ kind: "alert", id: "A-1" }, { kind: "alert", id: "A-3" }]).map((i) => i.id)).toEqual(["A-3"]);
    expect(new AnnounceQueue(store).has("A-2")).toBe(true);
  });

  it("puts a blocked item back at the head", () => {
    const q = new AnnounceQueue(memoryStore());
    q.offer([{ kind: "alert", id: "A-1" }, { kind: "alert", id: "A-2" }]);
    const first = q.next()!;
    q.retry(first);
    expect(q.pending).toBe(2);
    expect(q.next()?.id).toBe("A-1");
  });

  it("survives damaged storage", () => {
    const store = memoryStore();
    store.set("auditclue.voice.announced", "{not json");
    const q = new AnnounceQueue(store);
    expect(q.offer([{ kind: "alert", id: "A-1" }]).length).toBe(1);
  });
});

describe("wav helpers", () => {
  it("silentWav is a valid RIFF/WAVE blob", async () => {
    const b = silentWav(0.5, 8000);
    expect(b.type).toBe("audio/wav");
    const bytes = new Uint8Array(await b.arrayBuffer());
    expect(String.fromCharCode(...bytes.slice(0, 4))).toBe("RIFF");
    expect(bytes.length).toBe(44 + 8000);
  });

  it("encodeWav clips and encodes 16-bit samples; toBase64 round-trips", () => {
    const wav = encodeWav(new Float32Array([0, 1, -1, 2]), 16000);
    const v = new DataView(wav.buffer);
    expect(v.getUint32(24, true)).toBe(16000);
    expect([v.getInt16(44, true), v.getInt16(46, true), v.getInt16(48, true), v.getInt16(50, true)]).toEqual([
      0, 32767, -32768, 32767,
    ]);
    expect(atob(toBase64(wav)).length).toBe(wav.length);
  });
});
