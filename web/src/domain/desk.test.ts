import { describe, expect, it } from "vitest";
import { createMockSnapshot } from "../data/mock";
import type { Evidence, Finding, Hypothesis, Snapshot } from "./contract";
import {
  closedTray,
  deferFile,
  deskStack,
  exhibits,
  INSPECT_MS,
  lightLamp,
  lockState,
  newShift,
  parseShift,
  progressOf,
  requisitionConfirmation,
  requisitionProblem,
  requisitionViews,
  entriesWithoutDocument,
  pulledSlips,
  queuedSlips,
  tierWords,
  recordClosed,
  shiftReport,
  slipText,
  startFile,
  toggleNote,
  tryStamp,
  type LampKey,
} from "./desk";

const ev = (id: string, summary: string, level: number, doc: string): Evidence => ({
  evidence_id: id,
  kind: "supporting",
  source: "document",
  level,
  summary,
  ref: { type: "field", document_id: doc, field: "x", document_value: `v-${id}`, quote: `q-${id}` },
});

const hyp = (evidence: Evidence[]): Hypothesis =>
  ({ hypothesis_id: "H-1", supporting_evidence: evidence }) as unknown as Hypothesis;

const f = { finding_id: "F-1", fingerprint: "abc" };

describe("exhibits", () => {
  it("picks the strongest item per element, preferring one that names the person", () => {
    const h = hyp([
      ev("e1", "Contradiction (bank): Other Person", 4, "doc-a"),
      ev("e2", "Contradiction (bank): Ann Lee changed it", 3, "doc-b"),
      ev("e3", "Own benefit (payee): paid to Ann Lee", 4, "doc-c"),
      ev("e4", "Knowledge (email): Ann Lee wrote", 2, "doc-d"),
      ev("e5", "Knowledge (email): Ann Lee signed", 4, "doc-e"),
    ]);
    const [c, g, k] = exhibits(h, "Ann Lee");
    expect(c.documentId).toBe("doc-b");
    expect(c.quote).toBe("q-e2");
    expect(g.documentId).toBe("doc-c");
    expect(k.documentId).toBe("doc-e");
    expect(k.more).toBe(1);
  });
  it("a missing element has no evidence; sample documents stand in only for the mock", () => {
    const h = hyp([ev("e1", "A document", 4, "doc-a")]);
    expect(exhibits(h, null).every((e) => e.evidence === null)).toBe(true);
    expect(exhibits(h, null, true)[0].documentId).toBe("doc-a");
  });
});

describe("lamps and the lock", () => {
  const exs = exhibits(
    hyp([ev("a", "Contradiction (x)", 4, "d1"), ev("b", "Own benefit (x)", 4, "d2"), ev("c", "Knowledge (x)", 4, "d3")]),
    null,
  );
  it("a lamp lights only after the sheet was open long enough", () => {
    let s = newShift(0, 10);
    s = lightLamp(s, f, "ex1", INSPECT_MS - 1);
    expect(progressOf(s, f).lamps.ex1).toBeUndefined();
    s = lightLamp(s, f, "ex1", INSPECT_MS);
    expect(progressOf(s, f).lamps.ex1).toBe(true);
  });
  it("locked until all five lamps are lit and every note is ticked", () => {
    let s = newShift(0, 10);
    const notes = ["Acted on a superior's written instruction."];
    for (const l of ["ex1", "ex2", "ex3", "blame"] as LampKey[]) s = lightLamp(s, f, l, 5000);
    let lock = lockState(progressOf(s, f), notes, exs);
    expect(lock).toMatchObject({ locked: true, dark: ["words"] });
    s = lightLamp(s, f, "words", 5000);
    lock = lockState(progressOf(s, f), notes, exs);
    expect(lock.locked).toBe(true);
    expect(lock.unticked).toEqual(notes);
    s = toggleNote(s, f, notes[0]);
    expect(lockState(progressOf(s, f), notes, exs).locked).toBe(false);
  });
  it("lamps belong to the text: a new fingerprint starts dark", () => {
    const s = lightLamp(newShift(0, 0), f, "ex1", 5000);
    expect(progressOf(s, { ...f, fingerprint: "changed" }).lamps.ex1).toBeUndefined();
  });
  it("a missing exhibit keeps the stamp locked", () => {
    const lock = lockState({ lamps: { ex1: true, ex2: true, ex3: true, blame: true, words: true }, ticked: [], startedAt: 0 }, [], exhibits(hyp([]), null));
    expect(lock.locked).toBe(true);
    expect(lock.missing).toEqual(["ex1", "ex2", "ex3"]);
  });
});

describe("slips", () => {
  it("counts early stamps and names what is unread", () => {
    const exs = exhibits(hyp([ev("a", "Contradiction (x)", 4, "d1"), ev("b", "Own benefit (x)", 4, "d2"), ev("c", "Knowledge (x)", 4, "d3")]), null);
    let s = newShift(0, 0);
    s = lightLamp(lightLamp(lightLamp(lightLamp(s, f, "ex1", 3000), f, "ex3", 3000), f, "blame", 3000), f, "words", 3000);
    const lock = lockState(progressOf(s, f), [], exs);
    const r = tryStamp(s, lock);
    expect(r.shift.slips).toBe(1);
    expect(r.slip).toBe("Exception 01: you have not read EX-2. Nobody gets stamped on a hunch.");
    const r2 = tryStamp(r.shift, lock);
    expect(r2.slip).toMatch(/^Exception 02/);
    const open = tryStamp(r2.shift, { locked: false, dark: [], unticked: [], missing: [] });
    expect(open).toEqual({ shift: r2.shift, slip: null });
  });
  it("lists several dark lamps", () => {
    expect(slipText(3, { locked: true, dark: ["ex1", "blame", "words"], unticked: [], missing: [] })).toBe(
      "Exception 03: you have not read EX-1, who is not to blame and the exact words. Nobody gets stamped on a hunch.",
    );
  });
});

describe("stack and tray", () => {
  const snap = (): Snapshot => createMockSnapshot();
  it("ready findings by scale; not-yet files go to the bottom; sent and authorised ones leave", () => {
    const s = snap();
    const stack = deskStack(s);
    expect(stack.length).toBeGreaterThan(0);
    for (let i = 1; i < stack.length; i++) expect(stack[i - 1].amount).toBeGreaterThanOrEqual(stack[i].amount);
    const first = stack[0].finding.finding_id;
    const later = deskStack(s, deferFile(newShift(0, 0), first).deferred);
    expect(later[later.length - 1].finding.finding_id).toBe(first);
    for (const x of stack) {
      expect(x.finding.external_status).not.toBe("accused");
      expect(x.finding.authorization ?? null).toBeNull();
    }
  });
  it("the closed tray shows the snapshot's send state", () => {
    const s = snap();
    const f0 = s.findings[0] as Finding;
    f0.authorization = { status: "authorized", batch_id: "B", at: "", twofa_mode: "offline", twofa_verified: false };
    f0.external_status = "not_accused";
    expect(closedTray(s).find((c) => c.finding.finding_id === f0.finding_id)?.state).toBe("waiting");
    f0.authorization_stale = { reason: "text changed" };
    f0.authorization = null;
    expect(closedTray(s).find((c) => c.finding.finding_id === f0.finding_id)?.state).toBe("stale");
  });
});

describe("shift report", () => {
  it("counts closed files, times, lamps, slips and units", () => {
    let s = newShift(1000, 40);
    s = startFile(s, f, 2000);
    s = lightLamp(s, f, "ex1", 3000);
    s = lightLamp(s, f, "ex2", 3000);
    s = { ...s, slips: 2 };
    s = recordClosed(s, f, 92000);
    s = recordClosed(s, f, 99000); // once only
    const r = shiftReport(s, 49);
    expect(r).toMatchObject({ closed: 1, secondsPerFile: 90, inspected: 2, slips: 2, units: 9, unitsPerClosed: 9 });
    expect(r.wrongful).toBe("unknown until the organiser reports");
    expect(shiftReport(newShift(0, 5), 5)).toMatchObject({ closed: 0, secondsPerFile: null, unitsPerClosed: null });
  });
  it("a malformed stored shift starts a new one", () => {
    expect(parseShift("{bad", 7, 3)).toMatchObject({ startedAt: 7, startUnits: 3, slips: 0 });
    const s = lightLamp(newShift(1, 2), f, "ex1", 5000);
    expect(progressOf(parseShift(JSON.stringify(s), 9, 9), f).lamps.ex1).toBe(true);
  });
});

describe("the partner's tray", () => {
  it("queued slips come from the plan, in order, with tiers in plain words", () => {
    const q = queuedSlips([
      { entry_id: "GJ-1", tier: "T1", why: "two signals" },
      { entry_id: "GJ-2", tier: "T_COVER", why: "blind" },
    ]);
    expect(q.map((s) => s.entryId)).toEqual(["GJ-1", "GJ-2"]);
    expect(tierWords("T1")).toBe("where two signals meet");
    expect(tierWords("X_Y")).toBe("X Y");
    expect(queuedSlips(null)).toEqual([]);
  });
  it("pulled slips are the last bought requests, newest first, with what came back", () => {
    const s = createMockSnapshot();
    s.requests = [
      { request_id: "R-1", api_request_id: null, step: 1, entry_ids: ["E1"], hypothesis_ids: [], selection_reason: "a", units: 1, charged: true, cache_hit: false, is_control: false },
      { request_id: "R-2", api_request_id: null, step: 2, entry_ids: ["E2"], hypothesis_ids: [], selection_reason: "b", units: 1, charged: true, cache_hit: false, is_control: false },
    ];
    s.documents = [{ document_id: "doc-00000000000000000001", request_id: "R-2", entry_id: "E2", filename: "doc-00000000000000000001__invoice-7.html", content_type: "text/html", status: "served" }];
    const p = pulledSlips(s);
    expect(p[0].requestId).toBe("R-2");
    expect(p[0].returned).toEqual([{ documentId: "doc-00000000000000000001", label: "invoice-7.html", status: "served" }]);
    expect(p[1].returned).toEqual([]);
  });
});

describe("the requisition slip", () => {
  it("no reason, no document", () => {
    expect(requisitionProblem("GJ-1", "")).toBe("No reason, no document.");
    expect(requisitionProblem("GJ-1", "  too   short  ")).toBe("No reason, no document.");
    expect(requisitionProblem("../x", "a reason long enough to pass")).toMatch(/Name the entry/);
    expect(requisitionProblem("GJ-1", "x".repeat(201))).toMatch(/at most 200/);
    expect(requisitionProblem("GJ-2025-0001", "The payslip shows the account before the change.")).toBeNull();
  });
  it("the confirmation names the unit, and on the Final the dataset and the units left", () => {
    expect(requisitionConfirmation("GJ-1", "why  this one", "practice", "practice", 3)).toBe(
      "This asks the running loop to buy 1 unit: GJ-1. Reason: why this one Dataset: practice.",
    );
    expect(requisitionConfirmation("GJ-1", "why", "final", "final", 12)).toMatch(/FINAL, a real unit; 12 units left/);
  });
  it("the picker lists the file's entries without a document", () => {
    const s = createMockSnapshot();
    const f = s.findings[0];
    const h = s.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id);
    const ids = entriesWithoutDocument(s, f, h);
    const withDoc = new Set(s.documents.filter((d) => d.status !== "unavailable").map((d) => d.entry_id));
    for (const id of ids) expect(withDoc.has(id)).toBe(false);
  });
  it("a slip is requested, then acknowledged, then pulled with what came back", () => {
    const s = createMockSnapshot();
    const req = { inboxId: "abc", entryId: "GJ-9", reason: "The payslip shows the account.", at: 0 };
    expect(requisitionViews(s, [req], ["abc"])[0].state).toBe("requested");
    expect(requisitionViews(s, [req], null)[0].state).toBe("requested");
    expect(requisitionViews(s, [req], [])[0].state).toBe("acknowledged");
    s.requests = [{ request_id: "R-9", api_request_id: null, step: 9, entry_ids: ["GJ-9"], hypothesis_ids: [], selection_reason: "MANUAL: The payslip shows the account.", units: 1, charged: true, cache_hit: false, is_control: false }];
    s.documents = [...s.documents, { document_id: "doc-00000000000000000009", request_id: "R-9", entry_id: "GJ-9", filename: "payslip.pdf", content_type: "application/pdf", status: "served" }];
    const v = requisitionViews(s, [req], []);
    expect(v[0].state).toBe("pulled");
    expect(v[0].returned[0].label).toBe("payslip.pdf");
  });
});
