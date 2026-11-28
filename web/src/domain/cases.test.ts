import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { createMockSnapshot } from "../data/mock";
import { caseGroup, CASE_GROUPS, matchesSearch, orderBySeriousness, orderCases, severityOf } from "./cases";
import type { Snapshot } from "./contract";

const golden = JSON.parse(
  readFileSync(path.join(__dirname, "..", "..", "..", "tests", "golden", "snapshot.json"), "utf8"),
) as Snapshot;

describe("case groups", () => {
  it("puts findings and ready cases before open ones, whatever their score", () => {
    // Real exports give ready, accused and cleared cases topsis_score 0; the group still comes first.
    const order = CASE_GROUPS.map((g) => g.id);
    expect(order.indexOf("ready")).toBeLessThan(order.indexOf("open"));
    expect(order.indexOf("accused")).toBeLessThan(order.indexOf("open"));
    expect(order.indexOf("approved")).toBeLessThan(order.indexOf("open"));
  });

  it("groups every golden hypothesis by its state", () => {
    expect(Object.fromEntries(golden.hypotheses.map((h) => [h.hypothesis_id, caseGroup(golden, h)]))).toEqual({
      "H-021": "ready",
      "H-022": "open",
      "H-009": "accused",
      "H-070": "approved",
      "H-060": "open",
      "H-040": "open",
      "H-031": "cleared",
    });
  });

  it("calls a hypothesis with a candidates[] row a strong candidate", () => {
    const mock = createMockSnapshot();
    const h = mock.hypotheses.find((x) => x.hypothesis_id === "H-008")!;
    expect(caseGroup(mock, h)).toBe("strong");
  });
});

describe("display order and seriousness (task 25)", () => {
  it("follows the backend's display_order inside a group", () => {
    const mock = createMockSnapshot();
    const open = mock.hypotheses.filter((h) => caseGroup(mock, h) === "open");
    open.forEach((h, i) => (h.display_order = open.length - i));
    const shown = orderCases(mock, mock.hypotheses).filter((h) => caseGroup(mock, h) === "open");
    expect(shown.map((h) => h.hypothesis_id)).toEqual([...open].reverse().map((h) => h.hypothesis_id));
  });

  it("puts the case with a higher band first when sorted by seriousness", () => {
    const mock = createMockSnapshot();
    expect(severityOf(mock, mock.hypotheses.find((h) => h.hypothesis_id === "H-021")!)?.band).toBe("high");
    expect(orderBySeriousness(mock, mock.hypotheses)[0].hypothesis_id).toBe("H-021");
  });
});

describe("case search", () => {
  it("finds a case by a person's name, the subject or an ID", () => {
    const h = golden.hypotheses.find((x) => x.hypothesis_id === "H-021")!;
    const accused = golden.findings.find((f) => f.hypothesis_id === "H-021")!.accusation.name;
    expect(matchesSearch(golden, h, accused.split(" ")[0])).toBe(true);
    expect(matchesSearch(golden, h, "mockvale")).toBe(true);
    expect(matchesSearch(golden, h, "h-021")).toBe(true);
    expect(matchesSearch(golden, h, "nobody-here")).toBe(false);
  });
});
