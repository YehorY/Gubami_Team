import { describe, expect, it } from "vitest";
import type { Hypothesis, RunEvent, Snapshot } from "./contract";
import { buildSteps, formatRef, pointsChange, roleLines, scatterZones } from "./view";

// Run log lines taken from the contract (§3).
const runlog: RunEvent[] = [
  { seq: 40, type: "ranking", step: 7, top: [{ hypothesis_id: "H-021", rank: 1 }, { hypothesis_id: "H-009", rank: 2 }] },
  { seq: 41, type: "request", step: 7, request_id: "R-007", entry_ids: ["GJ-2025-0021877", "GJ-2025-0021902"], hypothesis_ids: ["H-021", "H-022"], selection_reason: "Top hypothesis H-021", units: 2, charged: true, cache_hit: false, is_control: false },
  { seq: 42, type: "documents", step: 7, served: [{ document_id: "doc_8f2a41", entry_id: "GJ-2025-0021877" }], unavailable: [{ entry_id: "GJ-2025-0021902", status: "unavailable", reason: "Invoice not on file" }] },
  { seq: 43, type: "comparison", step: 7, entry_id: "GJ-2025-0021877", document_id: "doc_8f2a41", fields: [{ field: "bank_account", document_value: "…4471", registry_value: "…4471", match: true, meaning: "supplier bank = employee payroll bank" }], evidence_ids: ["EV-014"] },
  { seq: 44, type: "state_change", step: 7, hypothesis_id: "H-021", from: "EVIDENCE_REQUESTED", to: "SUSPICION", evidence_points_before: 12, evidence_points_after: 39 },
  { seq: 45, type: "ranking", step: 8, top: [{ hypothesis_id: "H-022", rank: 1 }, { hypothesis_id: "H-009", rank: 2 }] },
  { seq: 52, type: "pbc_rejected", step: 9, entry_ids: ["GJ-2025-0030001"], http_status: 422, code: "CLARIFICATION_REQUIRED", reason: "no_evidence", units: 0 },
];

const snapshot = {
  nodes: [{ node_id: "S:M", kind: "subject", label: "Mockvale Supply Co", subject_id: "S:M", state: "READY_FOR_REVIEW" }],
  hypotheses: [
    {
      hypothesis_id: "H-021",
      subject_id: "S:M",
      supporting_evidence: [{ evidence_id: "EV-014", kind: "supporting" }],
      counter_evidence: [],
    },
  ],
  documents: [{ document_id: "doc_8f2a41", entry_id: "GJ-2025-0021877", status: "served" }],
} as unknown as Snapshot;

describe("buildSteps", () => {
  const steps = buildSteps(runlog, snapshot);

  it("makes one card per paid or rejected request", () => {
    expect(steps.map((s) => [s.n, s.kind])).toEqual([
      [7, "request"],
      [9, "rejected"],
    ]);
  });

  it("collects what one request caused", () => {
    const step = steps[0];
    expect(step.entryIds).toEqual(["GJ-2025-0021877", "GJ-2025-0021902"]);
    expect(step.units).toBe(2);
    expect(step.docs).toEqual([
      { id: "doc_8f2a41", status: "served" },
      { id: "GJ-2025-0021902", status: "unavailable" },
    ]);
    expect(step.points).toEqual({ before: 12, after: 39 });
    expect(step.state).toEqual({ from: "EVIDENCE_REQUESTED", to: "SUSPICION" });
  });

  it("treats a matching field as incriminating when it backs supporting evidence", () => {
    expect(steps[0].comparison).toMatchObject({
      field: "bank account",
      ledger: "…4471",
      document: "…4471",
      tone: "bad",
    });
  });

  it("shows how the ranking moved", () => {
    expect(steps[0].before.map((r) => [r.id, r.name])).toEqual([
      ["H-021", "Mockvale Supply Co"],
      ["H-009", null],
    ]);
    expect(steps[0].after.map((r) => [r.id, r.move])).toEqual([
      ["H-022", "new"],
      ["H-009", "="],
    ]);
  });

  it("charges nothing for a rejected request and says why", () => {
    expect(steps[1].units).toBe(0);
    expect(steps[1].banner).toContain("no evidence");
    expect(steps[1].docs).toEqual([]);
  });
});

describe("pointsChange", () => {
  it("returns the latest change in evidence points for a hypothesis", () => {
    expect(pointsChange(runlog, "H-021")).toEqual({ before: 12, after: 39, step: 7 });
    expect(pointsChange(runlog, "H-404")).toBeNull();
  });
});

describe("formatRef", () => {
  it("names the exact place a reference points to", () => {
    expect(formatRef({ type: "field", document_id: "doc_1", page: 1, field: "bank_account" })).toBe(
      "doc_1 · page 1 · field bank account",
    );
    expect(formatRef({ type: "row", file: "supplier-list.csv", row: null, note: "no match" })).toBe(
      "supplier-list.csv · no match",
    );
    expect(formatRef({ type: "row", file: "authority-matrix.csv", row: 4 })).toBe(
      "authority-matrix.csv · row 4",
    );
    expect(formatRef({ type: "entries", entry_ids: ["a", "b"] })).toBe("2 entries");
    expect(formatRef({ type: "passage", file: "policy.pdf", page: 2, passage: "paid on 30-day terms" })).toBe(
      "policy.pdf · page 2 · “paid on 30-day terms”",
    );
    expect(formatRef(null)).toBe("");
  });
});

describe("roleLines", () => {
  it("lists only the roles a person actually has", () => {
    expect(roleLines({ preparer: 0, approver: 11, beneficiary: 0, interested_party: true })).toEqual([
      "approver of 11 entries",
      "interested party",
    ]);
    expect(roleLines({ preparer: 1, approver: 0, beneficiary: 0, interested_party: false })).toEqual([
      "preparer of 1 entry",
    ]);
  });
});

describe("scatterZones", () => {
  const h = (state: string, points: number, exposure: number) =>
    ({ state, evidence_points: points, severity: { suspected_exposure: exposure } }) as unknown as Hypothesis;

  it("draws the points line at the weakest hypothesis that reached review", () => {
    const zones = scatterZones([
      h("ACCUSED", 44, 61_200),
      h("READY_FOR_REVIEW", 39, 29_400),
      h("SUSPICION", 17, 84_000),
      h("WITHDRAWN", 10, 5_000),
    ]);
    expect(zones.points).toBe(39);
    expect(zones.exposure).toBe((29_400 + 61_200) / 2);
  });

  it("draws no points line before anything reaches review", () => {
    expect(scatterZones([h("SUSPICION", 17, 84_000)])).toEqual({ points: null, exposure: 84_000 });
    expect(scatterZones([])).toEqual({ points: null, exposure: null });
  });
});
