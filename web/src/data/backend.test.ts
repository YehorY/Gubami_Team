import { describe, expect, it } from "vitest";
import { createMockBackend } from "./backend";

const state = async (backend: ReturnType<typeof createMockBackend>) => {
  const { snapshot } = await backend.load();
  const finding = snapshot.findings.find((f) => f.finding_id === "F-004")!;
  const hypothesis = snapshot.hypotheses.find((h) => h.hypothesis_id === "H-021")!;
  const accusation = snapshot.accusations.find((a) => a.finding_id === "F-004")!;
  return { snapshot, finding, hypothesis, accusation };
};

describe("mock backend", () => {
  it("moves an approved finding to the tray without sending it", async () => {
    const backend = createMockBackend();
    await backend.review("F-004", "approved");
    const { finding, hypothesis, accusation } = await state(backend);
    expect(finding.review.decision).toBe("approved");
    expect(hypothesis.state).toBe("APPROVED_FOR_SUBMISSION");
    expect(finding.external_status).toBe("not_accused");
    expect(accusation.status).toBe("not_sent");
  });

  it("refuses to review a finding that failed verification", async () => {
    await expect(createMockBackend().review("F-006", "approved")).rejects.toThrow(/409/);
  });

  it("requires a reason to reject", async () => {
    const backend = createMockBackend();
    await expect(backend.review("F-004", "rejected", " ")).rejects.toThrow(/reason/i);
    await backend.review("F-004", "rejected", "Bank match is a coincidence");
    const { finding, hypothesis } = await state(backend);
    expect(finding.review).toMatchObject({ decision: "rejected", reason: "Bank match is a coincidence" });
    expect(hypothesis.state).toBe("SUSPICION");
  });

  it("refuses to accuse on a finding that is not approved", async () => {
    await expect(createMockBackend().accuse(["F-004"], null)).rejects.toThrow(/409/);
  });

  it("answers a practice accusation at once", async () => {
    const backend = createMockBackend();
    await backend.review("F-004", "approved");
    await backend.accuse(["F-004"], null);
    const { finding, hypothesis, accusation } = await state(backend);
    expect(finding.external_status).toBe("accused");
    expect(hypothesis.state).toBe("ACCUSED");
    expect(accusation.practice_result).toMatchObject({ correct: true, found: 2, culprits: 6 });
    await expect(backend.withdraw(accusation.accusation_id!)).rejects.toThrow(/409/);
  });

  it("asks for a one-time code on the final and lets an accusation be withdrawn", async () => {
    const backend = createMockBackend({ profile: "final" });
    await backend.review("F-004", "approved");
    expect(await backend.requestOtp(["F-004"])).toMatchObject({ twofa_mode: "vonage", finding_ids: ["F-004"] });
    await expect(backend.accuse(["F-004"], "12")).rejects.toThrow(/403/);
    await backend.accuse(["F-004"], "123456");
    let s = await state(backend);
    expect(s.accusation.practice_result).toBeNull();
    expect(s.hypothesis.state).toBe("ACCUSED");
    await backend.withdraw(s.accusation.accusation_id!);
    s = await state(backend);
    expect(s.hypothesis.state).toBe("WITHDRAWN");
    expect(s.finding.external_status).toBe("withdrawn");
  });

  it("refuses an approval that does not acknowledge every review note (task 46)", async () => {
    const note = "instruction from Hector B. Mockline on 2025-03-01 [doc-99990000000000000a01]: review who is responsible";
    const backend = createMockBackend({ reviewNotes: { "F-004": [note] } });
    expect((await state(backend)).finding.review_notes).toEqual([note]);
    await expect(backend.review("F-004", "approved")).rejects.toMatchObject({
      code: "review_notes_unacknowledged",
      details: { review_notes: [note] },
    });
    await backend.review("F-004", "rejected", "no"); // a rejection needs no acknowledgement
    const other = createMockBackend({ reviewNotes: { "F-004": [note] } });
    await other.review("F-004", "approved", undefined, undefined, [note]);
    expect((await state(other)).finding.review.decision).toBe("approved");
  });

  it("checks an offline code that is sent, as the server does (task 40)", async () => {
    const backend = createMockBackend({ profile: "final", twofa: "offline", pipeline: "later" });
    await backend.review("F-004", "approved");
    const otp = await backend.requestOtp(["F-004"]);
    expect(otp.offline_code).toMatch(/^\d+$/);
    await expect(backend.accuse(["F-004"], "000000")).rejects.toThrow(/403/);
    const result = await backend.accuse(["F-004"], otp.offline_code!);
    expect(result.accusations[0].status).toBe("authorized");
  });

  it("skips the code when two-factor is offline", async () => {
    const backend = createMockBackend({ profile: "final", twofa: "offline" });
    await backend.review("F-004", "approved");
    expect(await backend.requestOtp(["F-004"])).toMatchObject({ twofa_mode: "offline" });
    await backend.accuse(["F-004"], null);
    expect((await state(backend)).accusation.status).toBe("sent");
  });
});

describe("mock data", () => {
  it("gives every hypothesis the evidence points the backend's formula would", async () => {
    const { evidencePoints } = await import("./mock");
    const { snapshot, runlog } = await createMockBackend().load();
    expect(Object.fromEntries(snapshot.hypotheses.map((h) => [h.hypothesis_id, h.evidence_points]))).toEqual({
      "H-021": 39,
      "H-017": 30,
      "H-008": 12,
      "H-012": 3,
      "H-026": 1,
      "H-030": 30,
      "H-019": 3,
      "H-033": 30,
      "H-035": 36,
      "H-037": 3,
    });
    for (const h of snapshot.hypotheses) {
      expect(h.evidence_points).toBe(evidencePoints(h.supporting_evidence));
      // The last change the run log records must land on the snapshot's value.
      const last = runlog.findLast(
        (e) => e.type === "state_change" && e.hypothesis_id === h.hypothesis_id && e.evidence_points_after != null,
      );
      if (last) expect(last.evidence_points_after).toBe(h.evidence_points);
    }
  });
});
