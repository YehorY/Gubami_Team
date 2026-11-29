import { describe, expect, it } from "vitest";
import { createMockSnapshot } from "../data/mock";
import { mockOperatorStatus } from "../data/operator";
import { agentFeed, askOf, countdown, efficiencyRows, hhmmss, isToolEcho, loopSign, needsYou, nextBatch, operatorStrip, toFind } from "./operator";
import { partnerLine } from "./desk";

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

describe("task 75 display fixes", () => {
  const echo = "agent tell_note: queued note (91d48aa38359) in data/practice/state/inbox.jsonl; the running loop acts on it";
  it("tells the MCP server's tool echoes from the agent's own notes", () => {
    expect(isToolEcho(echo)).toBe(true);
    expect(isToolEcho("agent backup_once: refused: needs human_said")).toBe(true);
    expect(isToolEcho("Decision 1: human said 'cap 90, sweep 24'")).toBe(false);
    expect(isToolEcho("agent of change: not a tool")).toBe(false);
  });
  it("the partner line skips the echo and the drawer shows it as plumbing, not speech", () => {
    const notes = [
      { note_id: "n1", at: "2026-11-29T06:01:44+00:00", by: "agent" as const, text: "Halworth is ready." },
      { note_id: "n2", at: "2026-11-29T06:01:44+00:00", by: "agent" as const, text: echo },
    ];
    const snap = { ...snapshot, notes };
    expect(partnerLine(snap)).toBe("Halworth is ready.");
    const feed = agentFeed(snap, null);
    expect(feed.find((l) => l.text === echo)).toMatchObject({ kind: "tool", speech: false });
    expect(feed.find((l) => l.text === "Halworth is ready.")).toMatchObject({ kind: "note", speech: true });
  });
  it("renders times in local time", () => {
    const d = new Date("2026-11-29T06:01:44+00:00");
    expect(hhmmss("2026-11-29T06:01:44+00:00")).toBe(d.toTimeString().slice(0, 8));
  });
  it("signs a lost, stopped or not-buying loop for the desk", () => {
    expect(loopSign(status)).toBeNull();
    expect(loopSign(null)).toBeNull();
    expect(loopSign({ ...status, loop: { ...status.loop, alive: false, phase: "lost" } })).toContain("LOOP NOT RESPONDING");
    const idle = loopSign({ ...status, buying: { on: false, stop_reason: "stopped: no entry has a reason - long tail", paused: {} } });
    expect(idle).toContain("not buying (stopped: no entry has a reason)");
  });
  it("shows a ready case's current scale, not the alert's frozen text", () => {
    const f = snapshot.findings.find((x) => x.hypothesis_id === "H-021")!;
    const grown = { ...f, severity: { ...(f.severity ?? { documented_entries: [], band: "high" }), documented_amount: 99999, sentence: "Documented 99,999.00 over 6 entries." } };
    const snap = { ...snapshot, findings: snapshot.findings.map((x) => (x === f ? grown : x)) };
    const row = needsYou(snap, status).find((r) => r.hypothesisId === "H-021")!;
    expect(row.scale).toBe("Documented 99,999.00 over 6 entries.");
    expect(row.amount).toBe(99999);
  });
});
