import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import type { RunEvent, Snapshot } from "./contract";
import { buildSteps, pointsChange, scatterZones } from "./view";

// The backend's golden mocks (tests/golden at the repo root), read as the UI reads them.
const golden = path.join(__dirname, "..", "..", "..", "tests", "golden");
const snapshot = JSON.parse(readFileSync(path.join(golden, "snapshot.json"), "utf8")) as Snapshot;
const runlog = readFileSync(path.join(golden, "run.jsonl"), "utf8")
  .split("\n")
  .filter(Boolean)
  .map((line) => JSON.parse(line) as RunEvent);

describe("golden run", () => {
  const steps = buildSteps(runlog, snapshot);

  it("makes a card for every step that tried to request documents", () => {
    expect(steps.map((s) => [s.n, s.kind])).toEqual([
      [5, "request"],
      [6, "rejected"],
      [7, "request"],
      [8, "control"],
      [9, "request"],
      [10, "request"],
      [11, "queued"],
    ]);
  });

  it("marks the cache hit as free", () => {
    const step = steps.find((s) => s.n === 10)!;
    expect(step).toMatchObject({ cacheHit: true, units: 0 });
  });

  it("shows the rate-limited request as queued, with its entries and hypothesis", () => {
    const step = steps.find((s) => s.n === 11)!;
    expect(step.entryIds).toEqual(["GJ-2025-0099301", "GJ-2025-0099302"]);
    expect(step.hypothesisIds).toEqual(["H-040"]);
    expect(step.units).toBe(0);
    expect(step.banner).toContain("queued");
    expect(step.banner).toContain("retry after 30 s");
  });

  it("charges what the snapshot budget says was spent", () => {
    expect(steps.reduce((sum, s) => sum + s.units, 0)).toBe(snapshot.budget.spent);
  });

  it("reads the evidence points change for the top hypothesis", () => {
    expect(pointsChange(runlog, "H-021")).toEqual({ before: 12, after: 39, step: 7 });
  });

  it("splits the scatter at the weakest hypothesis that reached review", () => {
    const reviewed = snapshot.hypotheses
      .filter((h) => ["READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION", "ACCUSED"].includes(h.state))
      .map((h) => h.evidence_points);
    expect(scatterZones(snapshot.hypotheses).points).toBe(Math.min(...reviewed));
  });
});
