import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { backendKey } from "../data/backend";
import { carriedBy, caseGroup, clearedIn, defaultCase, orderCases, ownCaseElsewhere } from "./cases";
import type { Accusation, Snapshot } from "./contract";
import { resultIsCurrent } from "./view";

// Task 40: merged ready cases, who the accusation text clears, results of an earlier payload.
const golden = JSON.parse(
  readFileSync(path.join(__dirname, "..", "..", "..", "tests", "golden", "snapshot.json"), "utf8"),
) as Snapshot;

/** Golden plus a second ready case of F-004's person, merged into F-004, and a "Not to blame" row. */
function merged(): Snapshot {
  const s = structuredClone(golden);
  const primary = s.hypotheses.find((h) => h.hypothesis_id === "H-021")!;
  primary.finding_ids = ["F-004"];
  s.hypotheses.unshift({ ...structuredClone(primary), hypothesis_id: "H-023", display_order: 0, finding_ids: ["F-004"] });
  s.findings.find((f) => f.finding_id === "F-004")!.not_to_blame = [
    {
      text: "Dana T. Mockford (p-99902): approved within the authority matrix limit [doc-99990000000000000a01].",
      person_ids: ["p-99902"],
      refs: [{ type: "field", document_id: "doc-99990000000000000a01", field: "document", page: null }],
    },
  ];
  return s;
}

describe("a ready case merged into another case's finding", () => {
  const s = merged();
  const h023 = s.hypotheses.find((h) => h.hypothesis_id === "H-023")!;

  it("is never an actionless 'needs your decision' item: it points to the finding that carries it", () => {
    expect(carriedBy(s, h023).map((f) => f.finding_id)).toEqual(["F-004"]);
    expect(caseGroup(s, h023)).toBe("merged");
    expect(caseGroup(s, s.hypotheses.find((h) => h.hypothesis_id === "H-021")!)).toBe("ready");
  });

  it("is not the case the board opens on, even when it sorts first", () => {
    const ordered = [h023, ...orderCases(s, s.hypotheses).filter((h) => h !== h023)];
    expect(defaultCase(s, ordered)?.hypothesis_id).toBe("H-021");
  });
});

describe("the people around the culprit", () => {
  const s = merged();
  const h021 = s.hypotheses.find((h) => h.hypothesis_id === "H-021")!;
  const h023 = s.hypotheses.find((h) => h.hypothesis_id === "H-023")!;

  it("are cleared with the accusation's own sentence on every case the finding covers", () => {
    expect(clearedIn(s, h021, "p-99902").map((r) => r.text)).toEqual([
      "Dana T. Mockford (p-99902): approved within the authority matrix limit [doc-99990000000000000a01].",
    ]);
    expect(clearedIn(s, h023, "p-99902")).toHaveLength(1);
    expect(clearedIn(s, h021, "p-99901")).toEqual([]); // never the accused
  });

  it("never call the subject of another finding 'the trap': they have their own case", () => {
    const h009 = s.hypotheses.find((h) => h.hypothesis_id === "H-009")!;
    // p-99905 is on H-009 (F-002 is someone else's) and has F-006 on H-060.
    expect(ownCaseElsewhere(s, h009, "p-99905")?.finding_id).toBe("F-006");
    expect(ownCaseElsewhere(s, h009, "p-99903")).toBeNull(); // F-002 covers H-009 itself
  });
});

describe("a practice result", () => {
  const f = golden.findings[0];
  const base: Accusation = {
    accusation_id: "acc_1",
    finding_id: f.finding_id,
    status: "sent",
    sent_at: null,
    twofa_mode: "offline",
    practice_result: { correct: true, found: 1, culprits: 6, wrong: 0, entries_matched: 42, entries_cited: 42 },
  };

  it("counts for the payload on screen only when it was sent for it", () => {
    expect(resultIsCurrent({ ...base, sent_payload_current: true }, f)).toBe(true);
    expect(resultIsCurrent({ ...base, sent_payload_current: false }, f)).toBe(false);
    // An older snapshot without the key: judged by the number of cited entries.
    expect(resultIsCurrent(base, f)).toBe(f.accusation.transaction_ids.length === 42);
    expect(resultIsCurrent({ ...base, practice_result: null }, f)).toBe(false);
  });
});

describe("the backend a board talks to", () => {
  it("comes from the backend parameters only, so ?case= and ?view= never make a new one", () => {
    expect(backendKey("?api=http%3A%2F%2F127.0.0.1%3A8001&case=H-1&view=graph")).toBe("api=http%3A%2F%2F127.0.0.1%3A8001");
    expect(backendKey("?case=H-1")).toBe("");
    expect(backendKey("?golden&case=H-1")).toBe("golden=");
  });
});

describe("follow-ups from tasks 37, 39 and 46", () => {
  it("files a withdrawn case approved again under Approved, and a plain withdrawn one under Withdrawn", () => {
    const s = structuredClone(golden);
    const h = s.hypotheses.find((x) => x.hypothesis_id === "H-021")!;
    const f = s.findings.find((x) => x.finding_id === "F-004")!;
    h.state = "WITHDRAWN";
    f.external_status = "withdrawn";
    f.withdrawn_at = "2026-11-28T10:00:00Z";
    f.review = { decision: null, reason: null, at: null };
    expect(caseGroup(s, h)).toBe("withdrawn");
    f.review = { decision: "approved", reason: null, at: "2026-11-28T11:00:00Z" };
    expect(caseGroup(s, h)).toBe("approved");
  });

  it("builds the replay from a run log with events and fields it does not know (new tiers, paused finders)", async () => {
    const { buildSteps } = await import("./view");
    const runlog = [
      { seq: 1, ts: "t", run_id: "r", type: "finder_paused", step: 1, finder: "x", tier: "T_COVER" },
      {
        seq: 2, ts: "t", run_id: "r", type: "request", step: 1, request_id: "R-1", hypothesis_ids: ["H-021"],
        entry_ids: ["GJ-1"], units: 1, selection_reason: "T5 rest tier: single signal", tier: "T5", is_control: false,
      },
    ] as unknown as Parameters<typeof buildSteps>[0];
    const steps = buildSteps(runlog, golden);
    expect(steps).toHaveLength(1);
    expect(steps[0].reason).toBe("T5 rest tier: single signal");
  });
});
