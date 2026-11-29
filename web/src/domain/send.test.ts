import { describe, expect, it } from "vitest";
import { createMockBackend } from "../data/backend";
import { createMockSnapshot } from "../data/mock";
import { caseGroup, CASE_GROUPS } from "./cases";
import type { Finding, Snapshot } from "./contract";
import {
  AUTHORIZATION_STALE_TEXT,
  decisionOffers,
  nextBatch,
  SEND_BLOCKED_TEXT,
  sendCounts,
  sendNote,
  sentSummary,
  trayLabel,
} from "./view";

// Task 61: findings[].send_blocked and findings[].authorization_stale (API_CONTRACT.md task 56),
// and the header's counts by accusation status (L6).

const finding = (s: Snapshot, id: string) => s.findings.find((f) => f.finding_id === id)!;
const hyp = (s: Snapshot, id: string) => s.hypotheses.find((h) => h.hypothesis_id === id)!;

describe("send_blocked", () => {
  const s = createMockSnapshot();
  const blocked = finding(s, "F-009");

  it("is its own case group, right after the decisions, not 'approved'", () => {
    expect(caseGroup(s, hyp(s, "H-033"))).toBe("blocked");
    const order = CASE_GROUPS.map((g) => g.id);
    expect(order.indexOf("blocked")).toBe(order.indexOf("ready") + 1);
  });

  it("carries the warning with the reason and the time of the attempt", () => {
    expect(sendNote(blocked)).toEqual({
      kind: "blocked",
      title: SEND_BLOCKED_TEXT,
      reason: blocked.send_blocked!.reason,
      since: "2026-11-29T02:00:04Z",
    });
  });

  it("offers no approve, reject or authorize", () => {
    expect(decisionOffers(s, blocked, false)).toEqual({ done: true, approve: false, reject: false, authorize: false });
    // Even approved without an authorisation, it never enters the next batch.
    const loose: Finding = { ...blocked, authorization: null };
    const s2 = { ...s, findings: s.findings.map((f) => (f === blocked ? loose : f)) };
    expect(nextBatch(s2).map((f) => f.finding_id)).not.toContain("F-009");
    expect(decisionOffers(s2, loose, false).authorize).toBe(false);
  });

  it("is never counted as waiting to send", () => {
    const c = sendCounts(s);
    expect(c.waiting).toBe(0);
    expect(c.blocked).toBe(1);
    expect(trayLabel(c).text).toBe("1 send outcome unknown");
    expect(trayLabel(c).text).not.toMatch(/waiting/);
  });

  it("does not apply once the person is accused", () => {
    const sent: Finding = { ...blocked, external_status: "accused", authorization: null };
    expect(sendNote(sent)).toBeNull();
  });
});

describe("authorization_stale", () => {
  const s = createMockSnapshot();
  const stale = finding(s, "F-011");

  it("says the approved text changed, with the reason, and offers Approve and Reject", () => {
    expect(sendNote(stale)).toMatchObject({ kind: "stale", title: AUTHORIZATION_STALE_TEXT, reason: stale.authorization_stale!.reason });
    expect(decisionOffers(s, stale, false)).toEqual({ done: false, approve: true, reject: true, authorize: false });
    expect(caseGroup(s, hyp(s, "H-035"))).toBe("ready");
  });

  it("goes once the current text is approved again", () => {
    const again: Finding = { ...stale, review: { decision: "approved", reason: null, at: "2026-11-29T03:00:00Z" } };
    expect(sendNote(again)).toBeNull();
    const s2 = { ...s, findings: s.findings.map((f) => (f === stale ? again : f)) };
    expect(decisionOffers(s2, again, false)).toMatchObject({ done: true, approve: false, reject: true, authorize: true });
  });

  it("is not shown on a withdrawn or accused finding", () => {
    expect(sendNote({ ...stale, external_status: "withdrawn" })).toBeNull();
    expect(sendNote({ ...stale, external_status: "accused" })).toBeNull();
  });

  it("is cleared by the mock once authorised", async () => {
    const backend = createMockBackend({ pipeline: "later" });
    const { snapshot } = await backend.load();
    await backend.review("F-011", "approved", undefined, finding(snapshot, "F-011").fingerprint);
    await backend.accuse(["F-011"], null);
    const after = finding((await backend.load()).snapshot, "F-011");
    expect(after.authorization_stale).toBeUndefined();
    expect(after.authorization?.status).toBe("authorized");
  });
});

describe("header counts (L6)", () => {
  it("count by accusation status: a withdrawn accusation is not sent", () => {
    const c = sendCounts(createMockSnapshot());
    expect(c).toEqual({ approved: 0, waiting: 0, blocked: 1, sent: 1, withdrawn: 1, failed: 0 });
    expect(sentSummary(c)).toBe("1 sent · 1 withdrawn");
  });

  it("names failed ones and says when nothing went out", () => {
    const zero = { approved: 0, waiting: 0, blocked: 0, sent: 0, withdrawn: 0, failed: 0 };
    expect(sentSummary(zero)).toBeNull();
    expect(sentSummary({ ...zero, blocked: 1 })).toBeNull();
    expect(trayLabel(zero)).toEqual({ text: "Nothing to send", enabled: false });
    expect(sentSummary({ ...zero, withdrawn: 1 })).toBe("0 sent · 1 withdrawn");
    expect(trayLabel({ ...zero, sent: 2, failed: 1 }).text).toBe("Sent accusations · 2 sent · 1 failed");
  });

  it("puts the next batch first, then what is in flight", () => {
    const zero = { approved: 0, waiting: 0, blocked: 0, sent: 0, withdrawn: 0, failed: 0 };
    expect(trayLabel({ ...zero, approved: 2, blocked: 1 }).text).toBe("Authorize 2 approved…");
    expect(trayLabel({ ...zero, waiting: 1, blocked: 1 }).text).toBe("1 waiting · 1 outcome unknown");
    expect(trayLabel({ ...zero, waiting: 2 }).text).toBe("2 authorized · waiting to send");
  });

  it("an authorised finding with no block is waiting", async () => {
    const backend = createMockBackend({ pipeline: "later" });
    await backend.review("F-004", "approved");
    await backend.accuse(["F-004"], null);
    const c = sendCounts((await backend.load()).snapshot);
    expect(c).toMatchObject({ waiting: 1, blocked: 1, approved: 0 });
  });
});
