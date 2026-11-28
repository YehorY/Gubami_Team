import type { Accusation, Finding, Profile, RunEvent, Snapshot, State, TwofaMode } from "@/domain/contract";
import { createMockRunlog, createMockSnapshot, MOCK_FILES } from "./mock";

/** Everything the UI needs from the investigation backend (contract §5). */
export interface Backend {
  kind: "mock" | "live" | "snapshot";
  /** True when review and accusation actions are unavailable. */
  readOnly: boolean;
  load(): Promise<{ snapshot: Snapshot; runlog: RunEvent[] }>;
  review(findingId: string, decision: "approved" | "rejected", reason?: string): Promise<void>;
  requestOtp(): Promise<{ twofa_mode: TwofaMode }>;
  accuse(findingIds: string[], otpCode: string | null): Promise<void>;
  withdraw(accusationId: string): Promise<void>;
  /** Where the browser can open a cached document, or null if it cannot. */
  documentUrl(viewUrl: string | undefined): string | null;
  /**
   * The file behind a `view_url`: a requested document or a company-records file. Fetched with the
   * access token when there is one, so the token never appears in a link.
   */
  fetchDocument(viewUrl: string): Promise<Blob>;
}

/** Where the start screen keeps the access token: this browser tab only. */
export const TOKEN_KEY = "auditclue.token";

function storedToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

/**
 * `?api=<base>` talks to the backend; `?snapshot=<url>[&runlog=<url>]` shows
 * files read-only; `?golden` shows the backend's golden mocks read-only;
 * otherwise the mock, with `?profile=final` and `?twofa=offline` to rehearse
 * the final flow.
 */
export function backendFromLocation(search: string): Backend {
  const params = new URLSearchParams(search);
  const api = params.get("api");
  if (api) return createHttpBackend(api, storedToken());
  if (params.has("golden")) return createSnapshotBackend("/golden/snapshot.json", "/golden/run.jsonl", "/golden");
  const snapshot = params.get("snapshot");
  if (snapshot) return createSnapshotBackend(snapshot, params.get("runlog"));
  return createMockBackend({
    profile: params.get("profile") === "final" ? "final" : "practice",
    twofa: params.get("twofa") === "offline" ? "offline" : "vonage",
  });
}

async function send(url: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(url, { cache: "no-store", ...init });
  if (!response.ok) {
    const detail = await response.text().catch(() => "");
    throw new Error(`${response.status} ${response.statusText}${detail ? `: ${detail.slice(0, 200)}` : ""}`);
  }
  return response;
}

function parseRunlog(body: string): RunEvent[] {
  const trimmed = body.trim();
  if (!trimmed) return [];
  if (trimmed.startsWith("[")) return JSON.parse(trimmed) as RunEvent[];
  return trimmed.split("\n").filter(Boolean).map((line) => JSON.parse(line) as RunEvent);
}

export function createHttpBackend(base: string, token: string | null = null): Backend {
  const root = base.replace(/\/+$/, "");
  const auth: Record<string, string> = token ? { authorization: `Bearer ${token}` } : {};
  const request = async (url: string, init?: RequestInit) => {
    try {
      return await send(url, { ...init, headers: { ...init?.headers, ...auth } });
    } catch (e) {
      if (e instanceof Error && /^40[13]\b/.test(e.message)) {
        throw new Error(
          e.message.startsWith("401")
            ? "401: the access token is missing or wrong. Enter it on the start screen."
            : "403: this access token may look but not review or send.",
        );
      }
      throw e;
    }
  };
  const post = (path: string, body?: unknown) =>
    request(root + path, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  return {
    kind: "live",
    readOnly: false,
    async load() {
      const [snapshot, runlog] = await Promise.all([
        request(`${root}/snapshot`).then((r) => r.json() as Promise<Snapshot>),
        request(`${root}/runlog?after_seq=0`).then((r) => r.text()).then(parseRunlog),
      ]);
      return { snapshot, runlog };
    },
    async review(findingId, decision, reason) {
      await post(`/findings/${encodeURIComponent(findingId)}/review`, { decision, reason: reason ?? null });
    },
    async requestOtp() {
      const body = (await (await post("/accusations/otp")).json().catch(() => ({}))) as { twofa_mode?: TwofaMode };
      return { twofa_mode: body.twofa_mode === "offline" ? "offline" : "vonage" };
    },
    async accuse(findingIds, otpCode) {
      await post("/accusations", { finding_ids: findingIds, otp_code: otpCode });
    },
    async withdraw(accusationId) {
      await request(`${root}/accusations/${encodeURIComponent(accusationId)}`, { method: "DELETE" });
    },
    documentUrl: (viewUrl) => (viewUrl ? root + viewUrl : null),
    fetchDocument: async (viewUrl) => (await request(root + viewUrl)).blob(),
  };
}

/** Read-only files. With `documentsBase`, a document's `view_url` is opened under it. */
export function createSnapshotBackend(
  snapshotUrl: string,
  runlogUrl: string | null,
  documentsBase: string | null = null,
): Backend {
  const readOnly = async () => {
    throw new Error("This is a read-only snapshot. Connect a backend with ?api= to review or accuse.");
  };
  return {
    kind: "snapshot",
    readOnly: true,
    async load() {
      const snapshot = (await (await send(snapshotUrl)).json()) as Snapshot;
      const runlog = runlogUrl ? parseRunlog(await (await send(runlogUrl)).text()) : [];
      return { snapshot, runlog };
    },
    review: readOnly,
    requestOtp: readOnly,
    accuse: readOnly,
    withdraw: readOnly,
    documentUrl: (viewUrl) => (documentsBase && viewUrl ? documentsBase + viewUrl : null),
    async fetchDocument(viewUrl) {
      if (!documentsBase) throw new Error("This snapshot comes without its files.");
      return (await send(documentsBase + viewUrl)).blob();
    },
  };
}

/** An in-memory backend that follows the contract's rules, for demos and tests. */
export function createMockBackend(
  options: { profile?: Profile; twofa?: TwofaMode } = {},
): Backend {
  const twofa = options.twofa ?? "vonage";
  const snapshot = createMockSnapshot();
  snapshot.profile = options.profile ?? "practice";
  for (const a of snapshot.accusations) a.twofa_mode = twofa;
  const runlog = createMockRunlog();

  const finding = (id: string): Finding => {
    const found = snapshot.findings.find((f) => f.finding_id === id);
    if (!found) throw new Error(`404: no finding ${id}`);
    return found;
  };
  const setState = (f: Finding, state: State) => {
    const h = snapshot.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id);
    if (!h) return;
    h.state = state;
    for (const n of snapshot.nodes) {
      if (n.node_id === f.person_id || n.node_id === h.subject_id) n.state = state;
    }
    for (const e of snapshot.edges) {
      if (e.person_id === f.person_id && e.subject_id === h.subject_id) e.state = state;
    }
  };

  return {
    kind: "mock",
    readOnly: false,
    async load() {
      return { snapshot: structuredClone(snapshot), runlog };
    },
    async review(findingId, decision, reason) {
      const f = finding(findingId);
      if (f.verification_status !== "passed") throw new Error("409: verification has not passed");
      if (decision === "rejected" && !reason?.trim()) throw new Error("400: a reason is required to reject");
      f.review = { decision, reason: reason?.trim() || null, at: new Date().toISOString() };
      setState(f, decision === "approved" ? "APPROVED_FOR_SUBMISSION" : "SUSPICION");
    },
    async requestOtp() {
      return { twofa_mode: twofa };
    },
    async accuse(findingIds, otpCode) {
      const batch = findingIds.map(finding);
      if (batch.some((f) => f.review.decision !== "approved")) throw new Error("409: a finding is not approved");
      const final = snapshot.profile === "final";
      if (final && twofa === "vonage" && !/^\d{6}$/.test(otpCode ?? "")) throw new Error("403: wrong one-time code");
      for (const f of batch) {
        const found = Math.max(0, ...snapshot.accusations.map((a) => a.practice_result?.found ?? 0)) + 1;
        const id = `acc_${String(snapshot.accusations.filter((a) => a.accusation_id).length + 1).padStart(4, "0")}`;
        const record = snapshot.accusations.find((a) => a.finding_id === f.finding_id);
        const sent: Accusation = {
          accusation_id: id,
          finding_id: f.finding_id,
          status: "sent",
          sent_at: new Date().toISOString(),
          twofa_mode: twofa,
          practice_result: final
            ? null
            : {
                correct: true,
                found,
                culprits: 6,
                wrong: 0,
                entries_matched: f.accusation.transaction_ids.length,
                entries_cited: f.accusation.transaction_ids.length,
              },
        };
        if (record) Object.assign(record, sent);
        else snapshot.accusations.push(sent);
        f.accusation_id = id;
        f.external_status = "accused";
        setState(f, "ACCUSED");
      }
    },
    async withdraw(accusationId) {
      if (snapshot.profile !== "final") throw new Error("409: practice accusations cannot be withdrawn");
      const record = snapshot.accusations.find((a) => a.accusation_id === accusationId);
      if (!record) throw new Error(`404: no accusation ${accusationId}`);
      record.status = "withdrawn";
      const f = finding(record.finding_id);
      f.external_status = "withdrawn";
      setState(f, "WITHDRAWN");
    },
    documentUrl: () => null,
    async fetchDocument(viewUrl) {
      const file = MOCK_FILES[viewUrl];
      if (!file) throw new Error("This file is not part of the sample data.");
      return new Blob([file.body], { type: file.type });
    },
  };
}
