import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, createHttpBackend, createMockBackend } from "./backend";

// What the browser sends to auditclue/api.py, checked against API_CONTRACT.md ("For the frontend").

interface Call {
  url: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
}

function stubFetch(status: number, body: unknown) {
  const calls: Call[] = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    calls.push({
      url,
      method: init.method ?? "GET",
      headers: Object.fromEntries(Object.entries(init.headers ?? {}).map(([k, v]) => [k.toLowerCase(), String(v)])),
      body: typeof init.body === "string" ? JSON.parse(init.body) : init.body,
    });
    return new Response(typeof body === "string" ? body : JSON.stringify(body), {
      status,
      headers: { "content-type": "application/json" },
    });
  });
  return calls;
}

afterEach(() => vi.unstubAllGlobals());

describe("http backend", () => {
  it("sends the fingerprint with a review", async () => {
    const calls = stubFetch(200, {});
    await createHttpBackend("http://127.0.0.1:8000/").review("F-004", "approved", undefined, "ab".repeat(32));
    expect(calls[0]).toMatchObject({
      url: "http://127.0.0.1:8000/findings/F-004/review",
      method: "POST",
      headers: { "content-type": "application/json" },
      body: { decision: "approved", reason: null, fingerprint: "ab".repeat(32) },
    });
  });

  it("binds the one-time code to the batch and keeps what the server says about it", async () => {
    const calls = stubFetch(200, {
      twofa_mode: "vonage",
      expires_at: "2026-11-28T13:05:00Z",
      finding_ids: ["F-004"],
      sent_to: "••••••••47",
    });
    const otp = await createHttpBackend("http://x").requestOtp(["F-004"]);
    expect(calls[0].body).toEqual({ finding_ids: ["F-004"] });
    expect(calls[0].headers["content-type"]).toBe("application/json");
    expect(otp).toMatchObject({ twofa_mode: "vonage", sent_to: "••••••••47", expires_at: "2026-11-28T13:05:00Z" });
  });

  it("returns the 202 authorisation without claiming anything was sent", async () => {
    stubFetch(202, {
      batch_id: "b1",
      status: "authorized",
      twofa_mode: "offline",
      twofa_verified: false,
      accusations: [{ finding_id: "F-004", status: "authorized", accusation_id: null }],
    });
    const result = await createHttpBackend("http://x").accuse(["F-004"], null);
    expect(result.accusations[0].status).toBe("authorized");
  });

  it("sends Content-Type: application/json on DELETE", async () => {
    const calls = stubFetch(202, { status: "withdrawal_requested" });
    await createHttpBackend("http://x").withdraw("acc_1");
    expect(calls[0]).toMatchObject({ method: "DELETE", headers: { "content-type": "application/json" } });
  });

  it("calls the promote route with exactly the contract's keys", async () => {
    const calls = stubFetch(200, { status: "promoted", provisional: true, notice: "n" });
    const body = {
      person_id: "p-1",
      promoted_by: "A. Auditor",
      reason: "x".repeat(30),
      acknowledged_checks: ["c"],
      case_fingerprint: "0".repeat(64),
      employee_no: "123",
    };
    await createHttpBackend("http://x").promote("H-1", body);
    expect(calls[0]).toMatchObject({ url: "http://x/candidates/H-1/promote", method: "POST", body });
  });

  it("shows the server's error message and keeps code and details", async () => {
    stubFetch(409, {
      error: { code: "text_changed", message: "The text changed.", details: { fingerprint: "f", accusation: { reasoning: "new" } } },
    });
    const error = await createHttpBackend("http://x").review("F-004", "approved", undefined, "old").catch((e) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 409, code: "text_changed", message: "The text changed." });
    expect(error.details.accusation).toEqual({ reasoning: "new" });
  });

  it("keeps the server's sentence on a 403 that is not about the token", async () => {
    stubFetch(403, { error: { code: "otp_wrong", message: "The code is wrong. 2 attempts left." } });
    await expect(createHttpBackend("http://x").accuse(["F-004"], "000000")).rejects.toThrow("The code is wrong. 2 attempts left.");
  });
});

describe("http backend, polling and paths", () => {
  it("asks the run log only for what is new and skips torn lines", async () => {
    const urls: string[] = [];
    let round = 0;
    vi.stubGlobal("fetch", async (url: string) => {
      urls.push(url);
      if (url.endsWith("/snapshot")) return new Response(JSON.stringify({ run_id: "r1" }));
      round++;
      const body = round === 1 ? '{"seq":1,"type":"run_start"}\n{"seq":2,"ty' : '{"seq":2,"type":"stage0"}\n{"seq":3,"type":"ranking"}';
      return new Response(body);
    });
    const backend = createHttpBackend("http://x");
    expect((await backend.load()).runlog.map((e) => e.seq)).toEqual([1]);
    expect((await backend.load()).runlog.map((e) => e.seq)).toEqual([1, 2, 3]);
    expect(urls.filter((u) => u.includes("runlog"))).toEqual([
      "http://x/runlog?after_seq=0",
      "http://x/runlog?after_seq=1",
    ]);
  });

  it("never sends the token to a view_url that is not a path on the backend", async () => {
    const calls = stubFetch(200, {});
    const backend = createHttpBackend("http://x", "secret");
    await expect(backend.fetchDocument("//evil.example/a")).rejects.toThrow();
    await expect(backend.fetchDocument("https://evil.example/a")).rejects.toThrow();
    expect(calls).toHaveLength(0);
    await backend.fetchDocument("/records/company/staff-directory.csv");
    expect(calls[0]).toMatchObject({ url: "http://x/records/company/staff-directory.csv", headers: { authorization: "Bearer secret" } });
  });
});

describe("engine and research routes", () => {
  it("reads GET /engine and treats 503 as no panel", async () => {
    stubFetch(503, { error: { code: "engine_unavailable", message: "No dataset known yet." } });
    expect(await createHttpBackend("http://x").engine()).toBeNull();
  });

  it("hides a scheme brief on 404 and posts exactly the description", async () => {
    stubFetch(404, { error: { code: "not_found", message: "No research brief for this scheme." } });
    expect(await createHttpBackend("http://x").schemeBrief("price_drift")).toBeNull();
    const calls = stubFetch(200, { query: "q", check: { result: "passed", rule: null }, cached: false, results: [], summary: null, notice: "n" });
    await createHttpBackend("http://x").researchLookup("payments to a vendor with no address");
    expect(calls[0]).toMatchObject({
      url: "http://x/research/lookup",
      method: "POST",
      body: { description: "payments to a vendor with no address" },
    });
  });

  it("reports a blocked lookup with its rule", async () => {
    stubFetch(400, { error: { code: "unsafe_query", message: "query contains a name from the case", details: { rule: "case_name" } } });
    await expect(createHttpBackend("http://x").researchLookup("Mockvale")).rejects.toMatchObject({
      code: "unsafe_query",
      details: { rule: "case_name" },
    });
  });
});

describe("mock backend, server rules", () => {
  it("refuses a review of text the auditor did not see", async () => {
    const backend = createMockBackend();
    const error = await backend.review("F-004", "approved", undefined, "0".repeat(64)).catch((e) => e);
    expect(error).toMatchObject({ code: "text_changed" });
    expect(error.details.accusation.name).toBe("Dana Q. Mockford");
  });

  it("stops at authorised when the pipeline sends later", async () => {
    const backend = createMockBackend({ profile: "final", pipeline: "later" });
    const { snapshot } = await backend.load();
    const f = snapshot.findings.find((x) => x.finding_id === "F-004")!;
    await backend.review("F-004", "approved", undefined, f.fingerprint);
    const otp = await backend.requestOtp(["F-004"]);
    expect(otp.sent_to).toMatch(/47$/);
    const result = await backend.accuse(["F-004"], "123456");
    expect(result.accusations).toEqual([{ finding_id: "F-004", status: "authorized" }]);
    const after = (await backend.load()).snapshot.findings.find((x) => x.finding_id === "F-004")!;
    expect(after.authorization?.status).toBe("authorized");
    expect(after.external_status).toBe("not_accused");
  });

  it("promotes a strong candidate only with the stated reason rules", async () => {
    const backend = createMockBackend();
    const { snapshot } = await backend.load();
    const c = snapshot.candidates![0];
    const body = {
      person_id: c.person_id,
      promoted_by: "A. Auditor",
      reason: "Prepared and approved every payment to an employee with no badge, benefits or tax record.",
      acknowledged_checks: c.checks,
      case_fingerprint: c.case_fingerprint,
      employee_no: c.employee_no,
    };
    await expect(backend.promote(c.hypothesis_id, { ...body, reason: "probably guilty of this whole thing, I think" })).rejects.toMatchObject({
      code: "reason_invalid",
    });
    await expect(backend.promote(c.hypothesis_id, { ...body, employee_no: "1" })).rejects.toMatchObject({
      code: "employee_no_mismatch",
    });
    await backend.promote(c.hypothesis_id, body);
    const after = (await backend.load()).snapshot;
    const f = after.findings.find((x) => x.promoted);
    expect(f).toMatchObject({ person_id: c.person_id, promotion: { reason: body.reason } });
    expect(f!.accusation.reasoning.endsWith(body.reason)).toBe(true);
    await backend.revokePromotion(c.hypothesis_id, { person_id: c.person_id, revoked_by: "A. Auditor", reason: "Wrong person." });
    expect((await backend.load()).snapshot.findings.some((x) => x.promoted)).toBe(false);
  });
});
