import { describe, expect, it } from "vitest";
import { createMockSnapshot } from "../data/mock";
import { mockOperatorStatus } from "../data/operator";
import { agentFeed, askOf, countdown, efficiencyRows, needsYou, nextBatch, operatorStrip, toFind } from "./operator";

const snapshot = createMockSnapshot();
const now = new Date("2026-11-29T10:45:00");
const status = mockOperatorStatus(snapshot, now);

describe("needs you now", () => {
  it("lists only human alerts, urgent first, then by amount, each with its case", () => {
    const rows = needsYou(snapshot, status);
    expect(rows.map((r) => r.person)).toEqual(["Lee R. Mockford", "Dana K. Mockett", "Morgan A. Testwell"]);
    expect(rows.map((r) => r.ask)).toEqual(["send outcome unknown", "review", "decide on promotion"]);
    expect(rows.map((r) => r.hypothesisId)).toEqual(["H-017", "H-021", "H-008"]);
  });
  it("falls back to the snapshot's alerts without a live status", () => {
    expect(needsYou(snapshot, null).map((r) => r.id)).toEqual(["A-1a2b3c4d5e", "A-2b3c4d5e6f", "A-3c4d5e6f70"]);
  });
  it("names what each alert key asks", () => {
    expect(askOf("stale:F-1")).toBe("approve again");
    expect(askOf("register_hold:p:H")).toBe("answer a register question");
    expect(askOf("something_new:x")).toBe("something new");
  });
});

describe("operator strip and run bar", () => {
  it("says what the agent's loop does and turns red when the heartbeat is stale", () => {
    const live = operatorStrip(status);
    expect(live.stale).toBe(false);
    expect(live.text).toMatch(/^Operated by agent · reading batch 7 · batch 7 · units 62 of 120 · last tick \d\d:\d\d:\d\d$/);
    const lost = operatorStrip({ ...status, loop: { ...status.loop, alive: false, phase: "lost" } });
    expect(lost.stale).toBe(true);
    expect(lost.text).toContain("LOOP NOT RESPONDING");
    expect(operatorStrip(null).known).toBe(false);
  });
  it("counts down to the fixed points still ahead", () => {
    expect(countdown(now).map((p) => [p.label, p.minutes])).toEqual([
      ["Wave 1", 45], ["stop buying", 75], ["Wave 2", 120], ["hard stop", 180], ["close", 195]]);
    expect(countdown(new Date("2026-11-29T14:01:00"))).toEqual([]);
  });
  it("counts what is left to find", () => {
    expect(toFind(snapshot, status)).toEqual({ toFind: 6, sent: 1, authorisedWaiting: 0, readyForYou: 1,
                                               candidatesForYou: 1, held: 1 });
  });
});

describe("agent panel", () => {
  it("shows the agent's notes as speech and its actions, newest first", () => {
    const feed = agentFeed(snapshot, status);
    expect(feed[0]).toMatchObject({ kind: "note", speech: true });
    expect(feed.filter((l) => l.speech)).toHaveLength(3);
    expect(feed.some((l) => !l.speech && l.kind === "request" && l.tier === "T3")).toBe(true);
    const ats = feed.map((l) => l.at);
    expect([...ats].sort().reverse()).toEqual(ats);
  });
  it("shows the next batch and the units per tier", () => {
    expect(nextBatch(snapshot, null).map((p) => p.tier)).toEqual(["T3", "T2", "T_COVER"]);
    const rows = efficiencyRows(status);
    expect(rows.map((r) => r.tier)).toEqual(["T1", "T2", "T3", "T5", "T_COVER"]);
    expect(rows[0]).toMatchObject({ units: 12, productive: 7, share: 58 });
  });
});
