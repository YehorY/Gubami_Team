import type { Accusation, Finding, Profile, RunEvent, Snapshot, State, TwofaMode } from "@/domain/contract";
import { mockBriefing, type Briefing, type CaseAnswer } from "../domain/briefing";
import { silentWav, type BriefingAudioPart, type SaidLine } from "../domain/voice";
// Relative, not "@/": vitest runs without the path alias, and this is a runtime import.
import { reasonProblems } from "../domain/promotion";
import { createMockRunlog, createMockSnapshot, MOCK_FILES } from "./mock";

/**
 * An error the server answered with: `{"error": {"code", "message", "details"?}}`. `message` is the
 * server's one sentence and is shown as is; `code` is stable enough to branch on (`text_changed`).
 */
export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> | null = null,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

/** What `POST /accusations/otp` answers. Offline adds `notice` and `offline_code`; Vonage adds `sent_to`. */
export interface OtpChallenge {
  twofa_mode: TwofaMode;
  expires_at?: string;
  finding_ids?: string[];
  /** Vonage: the phone number, masked to its last 2 digits. */
  sent_to?: string;
  /** Offline: the code itself. Not a second factor. */
  offline_code?: string;
  notice?: string;
}

/** `202` from `POST /accusations`: recorded as authorised. Nothing is sent; the pipeline sends it later. */
export interface AccuseResult {
  batch_id: string | null;
  status: string;
  twofa_mode?: TwofaMode;
  twofa_verified?: boolean;
  accusations: { finding_id: string; status: string }[];
}

/** Body of `POST /candidates/{hypothesis_id}/promote` (all keys required, no others). */
export interface PromoteRequest {
  person_id: string;
  promoted_by: string;
  reason: string;
  acknowledged_checks: string[];
  case_fingerprint: string;
  employee_no: string;
}

export interface RevokeRequest {
  person_id: string;
  revoked_by: string;
  reason: string;
}

/** `GET /research/schemes/{scheme}` (task 29): background from web research; it never changes a case. */
export interface SchemeBrief {
  scheme: string;
  cluster_id?: string;
  title: string;
  description: string;
  ledger_signals: { text: string; sourced: boolean }[];
  documents: string[];
  free_records?: string[];
  innocent_lookalikes: string[];
  sources: { title: string; url: string }[];
  practice?: string | null;
  related: { cluster_id: string; title: string }[];
  basis?: string;
}

/** `200` from `POST /research/lookup`; a blocked query is `400 unsafe_query` (an ApiError). */
export interface LookupResult {
  query: string;
  check: { result: "passed" | string; rule: string | null };
  cached: boolean;
  results: { title: string; url: string; snippet: string }[];
  summary: string | null;
  notice: string;
}

/** `GET /engine` (task 33): the embedded ClickHouse panel. Read-only; poll rarely. */
export interface EngineView {
  engine: string;
  version: string | null;
  tables: { name: string; rows: number; bytes: number }[];
  queries: { count: number; total_ms: number; slowest: { label: string; ms: number; rows: number; sql: string }[] };
  ledger_lines: number | null;
}

/** Everything the UI needs from the investigation backend (contract §5 and API_CONTRACT.md). */
export interface Backend {
  kind: "mock" | "live" | "snapshot";
  /** What the board is connected to, shown on screen at all times: the API base, the snapshot URL, or "sample data". */
  address: string;
  /** True when review and accusation actions are unavailable. */
  readOnly: boolean;
  load(): Promise<{ snapshot: Snapshot; runlog: RunEvent[] }>;
  /**
   * Records a decision. `fingerprint` is the approval hash of the text on screen; if the text has
   * changed since, the server answers `409 text_changed` with the current text in `details`.
   */
  review(
    findingId: string,
    decision: "approved" | "rejected",
    reason?: string,
    fingerprint?: string,
    /** Task 46: an approval of a finding with `review_notes` names exactly those notes (else 409 review_notes_unacknowledged). */
    acknowledgedNotes?: string[],
  ): Promise<void>;
  /** Starts the second factor, bound to exactly these findings. */
  requestOtp(findingIds: string[]): Promise<OtpChallenge>;
  /** Records the batch as authorised (202). Sends nothing: the pipeline sends it later. */
  accuse(findingIds: string[], otpCode: string | null): Promise<AccuseResult>;
  /** Records a withdrawal request (Final only). Sends nothing. */
  withdraw(accusationId: string): Promise<void>;
  /** Records an auditor's promotion of a strong candidate. Sends nothing and authorises nothing. */
  promote(hypothesisId: string, body: PromoteRequest): Promise<{ notice?: string }>;
  revokePromotion(hypothesisId: string, body: RevokeRequest): Promise<void>;
  /** The ClickHouse panel, or null when the backend has none yet (503 engine_unavailable). */
  engine(): Promise<EngineView | null>;
  /** The scheme brief, or null when there is none (404) or this backend has no research. */
  schemeBrief(scheme: string): Promise<SchemeBrief | null>;
  /** A generic web lookup behind the server's case-name firewall. Never prefilled from the case. */
  researchLookup(description: string): Promise<LookupResult>;
  /** Where the browser can open a cached document, or null if it cannot. */
  documentUrl(viewUrl: string | undefined): string | null;
  /**
   * The file behind a `view_url`: a requested document or a company-records file. Fetched with the
   * access token when there is one, so the token never appears in a link.
   */
  fetchDocument(viewUrl: string): Promise<Blob>;
  /** Task 65: "Brief me" (reads only; never changes the case). Absent: this backend has no briefings. */
  briefing?(hypothesisId: string, person?: string | null): Promise<Briefing>;
  /** Task 65: a follow-up question on the case (rate limited by the server: 1 per 5 s). */
  askCase?(hypothesisId: string, question: string, person?: string | null): Promise<CaseAnswer>;
  /** Task 67: the spoken briefing (Gradium, server-side); 503 voice_unavailable without a key. */
  briefingAudio?(hypothesisId: string, part: BriefingAudioPart, person?: string | null): Promise<Blob>;
  /** Task 67: one open human alert as one spoken sentence. */
  alertAudio?(alertId: string): Promise<Blob>;
  /** Task 67: a short line spoken (replay: the board's announcer replays the agent's line from the cache). */
  sayAudio?(text: string, replay?: boolean): Promise<Blob>;
  /** Task 67: the operating agent's last spoken lines. */
  voiceSaid?(): Promise<{ said: SaidLine[]; available: boolean }>;
  /** Task 69: a requisition slip (one document, one reason, one unit) for the running loop's inbox. */
  operatorRequest?(entryId: string, reason: string): Promise<DeskRequestResult>;
  /** Task 67: a spoken question (wav, base64) transcribed by Gradium, then asked like a typed one. */
  askAudio?(
    hypothesisId: string,
    audioBase64: string,
    contentType: string,
    person?: string | null,
  ): Promise<{ transcript: string; answer: CaseAnswer | null; note?: string }>;
}

/** `202` from `POST /operator/request` (task 69): the inbox line written for the running loop. */
export interface DeskRequestResult {
  inbox_id: string;
  at: string;
  dataset: string;
  entry_id: string;
  reason: string;
  by: string;
  units: number;
}

/** Where the start screen keeps the access token: this browser tab only, one entry per backend origin. */
export const TOKEN_KEY = "auditclue.token";

/**
 * The storage key for the token of the backend at `base`, or null when `base` is not an http(s) URL.
 * Keyed by origin, so a link with another `?api=` never receives a token entered for this backend.
 */
export function tokenKey(base: string): string | null {
  try {
    const url = new URL(base.trim());
    return url.protocol === "http:" || url.protocol === "https:" ? `${TOKEN_KEY}@${url.origin}` : null;
  } catch {
    return null;
  }
}

export function readToken(base: string): string | null {
  const key = tokenKey(base);
  if (!key) return null;
  try {
    return window.sessionStorage.getItem(key);
  } catch {
    return null;
  }
}

export function saveToken(base: string, token: string): void {
  const key = tokenKey(base);
  if (!key) return;
  try {
    window.sessionStorage.setItem(key, token);
  } catch {
    // Storage can be unavailable; the board then asks the backend without a token.
  }
}

export function forgetToken(base: string): void {
  const key = tokenKey(base);
  try {
    if (key) window.sessionStorage.removeItem(key);
    window.sessionStorage.removeItem(TOKEN_KEY); // the unscoped entry older builds wrote
  } catch {
    // nothing stored
  }
}

/**
 * `?api=<base>` talks to the backend; `?snapshot=<url>[&runlog=<url>]` shows
 * files read-only; `?golden` shows the backend's golden mocks read-only;
 * otherwise the mock, with `?profile=final` and `?twofa=offline` to rehearse
 * the final flow, and `?send=later` to see authorised findings wait for the pipeline.
 */
/** The query parameters that choose the backend; `?case=`, `?view=` and `?reason=` do not. */
export const BACKEND_PARAMS = ["api", "golden", "snapshot", "runlog", "mock", "profile", "twofa", "send"] as const;

/** Only the backend-choosing part of a query string, in a stable order: a new value means a new backend. */
export function backendKey(search: string): string {
  const params = new URLSearchParams(search);
  const kept = new URLSearchParams();
  for (const key of BACKEND_PARAMS) for (const value of params.getAll(key)) kept.append(key, value);
  return kept.toString();
}

export function backendFromLocation(search: string): Backend {
  const params = new URLSearchParams(search);
  const api = params.get("api");
  if (api) return createHttpBackend(api, readToken(api));
  if (params.has("golden")) return createSnapshotBackend("/golden/snapshot.json", "/golden/run.jsonl", "/golden");
  const snapshot = params.get("snapshot");
  if (snapshot) return createSnapshotBackend(snapshot, params.get("runlog"));
  // A configured backend is never silently replaced by sample data; `?mock` asks for it explicitly.
  const configured = process.env.NEXT_PUBLIC_API_URL?.trim();
  if (configured && !params.has("mock")) return createHttpBackend(configured, readToken(configured));
  return createMockBackend({
    profile: params.get("profile") === "final" ? "final" : "practice",
    twofa: params.get("twofa") === "offline" ? "offline" : "vonage",
    pipeline: params.get("send") === "later" ? "later" : "instant",
  });
}

/** Reads the server's error body; falls back to the status line when it is not the contract's shape. */
export async function errorFrom(response: Response): Promise<ApiError> {
  const text = await response.text().catch(() => "");
  try {
    const err = (JSON.parse(text) as { error?: { code?: unknown; message?: unknown; details?: unknown } })?.error;
    if (err && typeof err.message === "string") {
      const details =
        err.details && typeof err.details === "object" ? (err.details as Record<string, unknown>) : null;
      return new ApiError(response.status, typeof err.code === "string" ? err.code : "error", err.message, details);
    }
  } catch {
    // not JSON: fall through to the status line
  }
  const line = `${response.status} ${response.statusText}`.trim();
  return new ApiError(response.status, "http_error", text ? `${line}: ${text.slice(0, 200)}` : line);
}

async function send(url: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(url, { cache: "no-store", ...init });
  if (!response.ok) throw await errorFrom(response);
  return response;
}

/** JSONL (or a JSON array). A torn or invalid line is left out, as the server does. */
export function parseRunlog(body: string): RunEvent[] {
  const trimmed = body.trim();
  if (!trimmed) return [];
  if (trimmed.startsWith("[")) {
    try {
      return JSON.parse(trimmed) as RunEvent[];
    } catch {
      // fall through: read it line by line
    }
  }
  return trimmed.split("\n").flatMap((line) => {
    if (!line.trim()) return [];
    try {
      const event = JSON.parse(line) as RunEvent;
      return event && typeof event === "object" && typeof event.seq === "number" ? [event] : [];
    } catch {
      return [];
    }
  });
}

/**
 * A `view_url` from the snapshot is a path on the API under `/documents/` or `/records/`. Anything
 * else (an absolute or protocol-relative URL, a backslash, a `.`/`..` segment, another API route)
 * would carry the bearer token elsewhere: refused.
 */
export function checkViewUrl(viewUrl: string): string {
  if (!isViewUrl(viewUrl)) {
    throw new ApiError(0, "bad_view_url", "This reference does not point to a file on the backend.");
  }
  return viewUrl;
}

function isViewUrl(viewUrl: string): boolean {
  if (!/^\/(?:documents|records)\/[^\\]+$/.test(viewUrl)) return false;
  return viewUrl.split("/").every((segment) => {
    try {
      const decoded = decodeURIComponent(segment);
      return decoded !== "." && decoded !== ".." && !/[\\/]/.test(decoded);
    } catch {
      return false;
    }
  });
}

const viewUrlOrNull = (viewUrl: string | undefined) => (viewUrl && isViewUrl(viewUrl) ? viewUrl : null);

export function createHttpBackend(base: string, token: string | null = null): Backend {
  const root = base.replace(/\/+$/, "");
  const auth: Record<string, string> = token ? { authorization: `Bearer ${token}` } : {};
  const request = async (url: string, init?: RequestInit) => {
    try {
      return await send(url, { ...init, headers: { ...init?.headers, ...auth } });
    } catch (e) {
      // Only a token problem gets our own words; every other error shows the server's sentence.
      if (e instanceof ApiError && e.status === 401) {
        throw new ApiError(401, e.code, "The access token is missing or wrong. Enter it on the start screen.");
      }
      throw e;
    }
  };
  // Every POST and DELETE carries Content-Type: application/json, even without a body (403 json_required).
  const json = (method: "POST" | "DELETE", path: string, body?: unknown) =>
    request(root + path, {
      method,
      headers: { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  // The run log is append-only and never renumbered: keep what we have and ask only for what is new.
  let events: RunEvent[] = [];
  let runId: string | null = null;
  return {
    kind: "live",
    address: root,
    readOnly: false,
    async load() {
      const after = events.length ? events[events.length - 1].seq : 0;
      const [snapshot, fresh] = await Promise.all([
        request(`${root}/snapshot`).then((r) => r.json() as Promise<Snapshot>),
        request(`${root}/runlog?after_seq=${after}`).then((r) => r.text()).then(parseRunlog),
      ]);
      if (runId !== null && snapshot.run_id !== runId) {
        // Another run is being served: start the log over.
        runId = snapshot.run_id;
        events = parseRunlog(await (await request(`${root}/runlog?after_seq=0`)).text());
        return { snapshot, runlog: events };
      }
      runId = snapshot.run_id;
      const last = events.length ? events[events.length - 1].seq : -Infinity;
      const added = fresh.filter((e) => e.seq > last).sort((a, b) => a.seq - b.seq);
      if (added.length) events = [...events, ...added];
      return { snapshot, runlog: events };
    },
    async review(findingId, decision, reason, fingerprint, acknowledgedNotes) {
      await json("POST", `/findings/${encodeURIComponent(findingId)}/review`, {
        decision,
        reason: reason ?? null,
        ...(fingerprint ? { fingerprint } : {}),
        ...(decision === "approved" && acknowledgedNotes?.length ? { acknowledged_review_notes: acknowledgedNotes } : {}),
      });
    },
    async requestOtp(findingIds) {
      const body = (await (await json("POST", "/accusations/otp", { finding_ids: findingIds })).json()) as Partial<OtpChallenge>;
      return { ...body, twofa_mode: body.twofa_mode === "offline" ? "offline" : "vonage" };
    },
    async accuse(findingIds, otpCode) {
      const response = await json("POST", "/accusations", { finding_ids: findingIds, otp_code: otpCode });
      return (await response.json()) as AccuseResult;
    },
    async withdraw(accusationId) {
      await json("DELETE", `/accusations/${encodeURIComponent(accusationId)}`);
    },
    async promote(hypothesisId, body) {
      const response = await json("POST", `/candidates/${encodeURIComponent(hypothesisId)}/promote`, body);
      return (await response.json()) as { notice?: string };
    },
    async revokePromotion(hypothesisId, body) {
      await json("POST", `/candidates/${encodeURIComponent(hypothesisId)}/promotion/revoke`, body);
    },
    async engine() {
      try {
        return (await (await request(`${root}/engine`)).json()) as EngineView;
      } catch (e) {
        if (e instanceof ApiError && (e.status === 503 || e.status === 404)) return null;
        throw e;
      }
    },
    async schemeBrief(scheme) {
      try {
        return (await (await request(`${root}/research/schemes/${encodeURIComponent(scheme)}`)).json()) as SchemeBrief;
      } catch (e) {
        if (e instanceof ApiError && e.status === 404) return null;
        throw e;
      }
    },
    async researchLookup(description) {
      return (await (await json("POST", "/research/lookup", { description })).json()) as LookupResult;
    },
    documentUrl: (viewUrl) => {
      const checked = viewUrlOrNull(viewUrl);
      return checked ? root + checked : null;
    },
    fetchDocument: async (viewUrl) => (await request(root + checkViewUrl(viewUrl))).blob(),
    async briefing(hypothesisId, person) {
      const q = person ? `?person=${encodeURIComponent(person)}` : "";
      return (await (await request(`${root}/cases/${encodeURIComponent(hypothesisId)}/briefing${q}`)).json()) as Briefing;
    },
    async askCase(hypothesisId, question, person) {
      const path = `/cases/${encodeURIComponent(hypothesisId)}/ask`;
      return (await (await json("POST", path, { question, person: person ?? null })).json()) as CaseAnswer;
    },
    // Task 67: audio is fetched with the token in the header, never in a URL (opus: small; joined chunks come as wav).
    async briefingAudio(hypothesisId, part, person) {
      const q = new URLSearchParams({ part, format: "opus", ...(person ? { person } : {}) });
      return (await request(`${root}/cases/${encodeURIComponent(hypothesisId)}/briefing/audio?${q}`)).blob();
    },
    async alertAudio(alertId) {
      return (await request(`${root}/voice/alert/${encodeURIComponent(alertId)}?format=opus`)).blob();
    },
    async sayAudio(text, replay) {
      return (await json("POST", "/voice/say?format=opus", { text, replay: Boolean(replay) })).blob();
    },
    async voiceSaid() {
      return (await (await request(`${root}/voice/said`)).json()) as { said: SaidLine[]; available: boolean };
    },
    async operatorRequest(entryId, reason) {
      return (await (await json("POST", "/operator/request", { entry_id: entryId, reason })).json()) as DeskRequestResult;
    },
    async askAudio(hypothesisId, audioBase64, contentType, person) {
      const path = `/cases/${encodeURIComponent(hypothesisId)}/ask/audio`;
      const body = { audio_base64: audioBase64, content_type: contentType, person: person ?? null };
      return (await (await json("POST", path, body)).json()) as { transcript: string; answer: CaseAnswer | null };
    },
  };
}

export interface Health {
  status: string;
  contract_version?: string;
  profile?: Profile | null;
  auth?: "required" | "disabled";
}

/** `GET /health`, without a token: "connected" or "cannot reach the backend" before opening the board. */
export async function probeHealth(base: string, signal?: AbortSignal): Promise<Health> {
  const response = await fetch(`${base.trim().replace(/\/+$/, "")}/health`, { cache: "no-store", signal });
  if (!response.ok) throw await errorFrom(response);
  return (await response.json()) as Health;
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
    address: snapshotUrl,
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
    promote: readOnly,
    revokePromotion: readOnly,
    engine: async () => null,
    schemeBrief: async () => null,
    researchLookup: readOnly,
    documentUrl: (viewUrl) => {
      const checked = viewUrlOrNull(viewUrl);
      return documentsBase && checked ? documentsBase + checked : null;
    },
    async fetchDocument(viewUrl) {
      if (!documentsBase) throw new Error("This snapshot comes without its files.");
      return (await send(documentsBase + checkViewUrl(viewUrl))).blob();
    },
  };
}

/** Sample briefs for the mock: invented wording, no real sources. */
const MOCK_BRIEFS: Record<string, SchemeBrief> = {
  phantom_supplier: {
    scheme: "phantom_supplier",
    cluster_id: "fictitious_vendor",
    title: "Paying a supplier that does not exist",
    description: "Invoices from a supplier set up by someone inside, paid into an account they control.",
    ledger_signals: [
      { text: "A supplier paid often but missing from the approved supplier list", sourced: true },
      { text: "Supplier bank details equal an employee's payroll account", sourced: false },
    ],
    documents: ["payee_setup", "invoice"],
    free_records: ["supplier list", "staff directory"],
    innocent_lookalikes: ["A new supplier onboarded in a hurry whose master record lags behind"],
    sources: [{ title: "Sample source (mock data)", url: "https://example.org/sample-brief" }],
    practice: "mock data",
    related: [],
    basis: "Mock data: invented for the sample board. A live backend serves the team's reviewed research.",
  },
};

/** A stand-in for the server's approval hash: any change to the payload changes it. Mock only. */
export function mockFingerprint(f: Pick<Finding, "hypothesis_id" | "person_id" | "accusation">): string {
  const text = JSON.stringify([f.hypothesis_id, f.person_id, f.accusation]);
  let out = "";
  for (let seed = 0; out.length < 64; seed++) {
    let h = 0x811c9dc5 ^ seed;
    for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 0x01000193);
    out += (h >>> 0).toString(16).padStart(8, "0");
  }
  return out.slice(0, 64);
}

/**
 * An in-memory backend that follows the server's rules, for demos and tests. With
 * `pipeline: "instant"` (the default) it also plays the pipeline: an authorised batch is sent at
 * once. With `"later"` it stops where the real server stops: authorised, waiting to send.
 */
export function createMockBackend(
  options: {
    profile?: Profile;
    twofa?: TwofaMode;
    pipeline?: "instant" | "later";
    /** Task 46: review notes per finding id, to rehearse their acknowledgement. */
    reviewNotes?: Record<string, string[]>;
  } = {},
): Backend {
  const twofa = options.twofa ?? "vonage";
  const instant = (options.pipeline ?? "instant") === "instant";
  const snapshot = createMockSnapshot();
  snapshot.profile = options.profile ?? "practice";
  for (const a of snapshot.accusations) a.twofa_mode = twofa;
  // A Final has no instant results: the organisers answer after the event.
  if (snapshot.profile === "final") for (const a of snapshot.accusations) a.practice_result = null;
  for (const f of snapshot.findings) if (f.authorization) f.authorization.twofa_mode = twofa;
  for (const f of snapshot.findings) if (options.reviewNotes?.[f.finding_id]) f.review_notes = options.reviewNotes[f.finding_id];
  const runlog = createMockRunlog();
  let otp: { ids: string[]; code: string | null } | null = null;

  const fail = (status: number, code: string, message: string, details?: Record<string, unknown>): never => {
    throw new ApiError(status, code, message, details ?? null);
  };
  const finding = (id: string): Finding =>
    snapshot.findings.find((f) => f.finding_id === id) ?? fail(404, "not_found", `404: no finding ${id}`);
  const setState = (hypothesisId: string, personId: string, state: State) => {
    const h = snapshot.hypotheses.find((x) => x.hypothesis_id === hypothesisId);
    if (!h) return;
    h.state = state;
    for (const n of snapshot.nodes) {
      if (n.node_id === personId || n.node_id === h.subject_id) n.state = state;
    }
    for (const e of snapshot.edges) {
      if (e.person_id === personId && e.subject_id === h.subject_id) e.state = state;
    }
  };
  const nameOf = (personId: string) =>
    snapshot.nodes.find((n) => n.person_id === personId)?.label ?? personId;

  return {
    kind: "mock",
    address: "sample data (no backend)",
    readOnly: false,
    async load() {
      for (const f of snapshot.findings) f.fingerprint = mockFingerprint(f);
      return { snapshot: structuredClone(snapshot), runlog };
    },
    async review(findingId, decision, reason, fingerprint, acknowledgedNotes) {
      const f = finding(findingId);
      if (f.verification_status !== "passed") fail(409, "not_verified", "409: verification has not passed");
      if (fingerprint && fingerprint !== mockFingerprint(f)) {
        fail(409, "text_changed", "The accusation text changed after you read it. Read it again and decide again.", {
          fingerprint: mockFingerprint(f),
          accusation: f.accusation,
        });
      }
      if (decision === "rejected" && !reason?.trim()) fail(400, "reason_required", "400: a reason is required to reject");
      // Task 46: an approval acknowledges exactly the finding's current review notes, in any order.
      const notes = f.review_notes ?? [];
      const acked = acknowledgedNotes ?? [];
      if (decision === "approved" && notes.length && (acked.length !== notes.length || notes.some((n) => !acked.includes(n)))) {
        fail(409, "review_notes_unacknowledged", "Acknowledge every review note before approving.", { review_notes: notes });
      }
      if (decision === "approved" && f.authorization) fail(409, "already_authorized", "409: already authorised");
      if (decision === "rejected") f.authorization = null;
      f.review = { decision, reason: reason?.trim() || null, at: new Date().toISOString() };
      setState(f.hypothesis_id, f.person_id, decision === "approved" ? "APPROVED_FOR_SUBMISSION" : "SUSPICION");
    },
    async requestOtp(findingIds) {
      if (findingIds.length === 0) fail(409, "nothing_to_accuse", "There is no approved finding to accuse.");
      for (const f of findingIds.map(finding)) {
        if (f.review.decision !== "approved") fail(409, "not_approved", `${f.finding_id} is not approved.`);
      }
      const expires_at = new Date(Date.now() + 300_000).toISOString().replace(/\.\d+Z$/, "Z");
      if (twofa === "offline") {
        otp = { ids: [...findingIds], code: "314159" };
        return {
          twofa_mode: twofa,
          expires_at,
          finding_ids: findingIds,
          offline_code: otp.code!,
          notice: "OFFLINE MODE: no SMS was sent and this code is not a second factor.",
        };
      }
      otp = { ids: [...findingIds], code: null };
      return { twofa_mode: twofa, expires_at, finding_ids: findingIds, sent_to: "••••••••47" };
    },
    async accuse(findingIds, otpCode) {
      const batch = findingIds.map(finding);
      if (batch.some((f) => f.review.decision !== "approved")) fail(409, "not_approved", "409: a finding is not approved");
      const final = snapshot.profile === "final";
      if (final && twofa === "vonage" && !/^\d{6}$/.test(otpCode ?? "")) fail(403, "otp_wrong", "403: wrong one-time code");
      if (otpCode && otp && otp.ids.join() !== findingIds.join()) {
        fail(403, "otp_batch_mismatch", "The code was issued for a different batch. Ask for a new code.");
      }
      // A code that is sent is always checked, offline too (API_CONTRACT.md §5).
      if (otpCode && otp?.code && otpCode !== otp.code) fail(403, "otp_wrong", "403: wrong one-time code");
      otp = null;
      const batchId = `batch_${Date.now().toString(36)}`;
      const at = new Date().toISOString().replace(/\.\d+Z$/, "Z");
      const result: AccuseResult = {
        batch_id: batchId,
        status: "authorized",
        twofa_mode: twofa,
        twofa_verified: twofa === "vonage" && final,
        accusations: [],
      };
      for (const f of batch) {
        if (f.authorization) {
          result.accusations.push({ finding_id: f.finding_id, status: "already_authorized" });
          continue;
        }
        result.accusations.push({ finding_id: f.finding_id, status: "authorized" });
        // The next export drops a stale authorisation once the current text is authorised.
        delete f.authorization_stale;
        f.authorization = { status: "authorized", batch_id: batchId, at, twofa_mode: twofa, twofa_verified: result.twofa_verified! };
        if (!instant) continue;
        // The pipeline's part: send it.
        f.authorization = null;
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
        setState(f.hypothesis_id, f.person_id, "ACCUSED");
      }
      return result;
    },
    async withdraw(accusationId) {
      if (snapshot.profile !== "final") fail(409, "practice_no_withdrawal", "409: practice accusations cannot be withdrawn");
      const record =
        snapshot.accusations.find((a) => a.accusation_id === accusationId) ??
        fail(404, "not_found", `404: no accusation ${accusationId}`);
      if (record.withdrawal_requested_at) fail(409, "already_requested", "A withdrawal was already requested.");
      record.withdrawal_requested_at = new Date().toISOString();
      if (!instant) return;
      record.status = "withdrawn";
      const f = finding(record.finding_id);
      f.external_status = "withdrawn";
      setState(f.hypothesis_id, f.person_id, "WITHDRAWN");
    },
    async promote(hypothesisId, body) {
      const c =
        snapshot.candidates?.find((x) => x.hypothesis_id === hypothesisId && x.person_id === body.person_id) ??
        fail(404, "not_found", "No such candidate on this hypothesis.");
      if (!c.promotable) fail(409, "not_promotable", "This case cannot be promoted.", { refusals: c.refusals });
      if (c.promotion?.current) fail(409, "already_promoted", "This case is already promoted on the same evidence.");
      if (body.case_fingerprint !== c.case_fingerprint) {
        fail(409, "case_changed", "The case changed. Read it again.", { case_fingerprint: c.case_fingerprint });
      }
      const missing = c.checks.filter((x) => !body.acknowledged_checks.includes(x));
      if (missing.length || body.acknowledged_checks.length !== c.checks.length) {
        fail(409, "acknowledgement_incomplete", "Acknowledge every open check.", { missing });
      }
      if (!body.promoted_by.trim()) fail(400, "promoted_by_required", "Enter your name.");
      if (body.employee_no.trim() !== c.employee_no) fail(400, "employee_no_mismatch", "The employee number does not match.");
      const others = snapshot.nodes.filter((n) => n.kind === "person" && n.person_id !== c.person_id).map((n) => n.label ?? "");
      const problems = reasonProblems(body.reason, others.filter(Boolean));
      if (problems.length) fail(400, "reason_invalid", problems.join(" "));
      const at = new Date().toISOString().replace(/\.\d+Z$/, "Z");
      c.promotion = { promoted_by: body.promoted_by, reason: body.reason, at, case_fingerprint: c.case_fingerprint, current: true };
      c.promoted = true;
      // The export's part: the promoted finding appears.
      const name = nameOf(c.person_id);
      const h = snapshot.hypotheses.find((x) => x.hypothesis_id === hypothesisId)!;
      const reason = body.reason.trim().endsWith(".") ? body.reason.trim() : `${body.reason.trim()}.`;
      snapshot.findings.push({
        finding_id: `F-${c.person_id}`,
        hypothesis_id: hypothesisId,
        person_id: c.person_id,
        responsibility_basis: h.persons.find((p) => p.person_id === c.person_id)?.roles ?? [],
        verification_status: "passed",
        failed_checks: [],
        suspected_exposure: h.severity.suspected_exposure,
        verified_loss: null,
        policy_refs: [],
        accusation: {
          name,
          employee_id: c.employee_no,
          transaction_ids: h.entry_ids.length ? h.entry_ids.slice(0, 5) : ["GJ-2025-0003318"],
          document_ids: [],
          reasoning: `${name} prepared and approved the salary payments to an employee with no badge, benefits or tax record. No document shows ${c.missing_elements.join(", ")}. That ${name} is responsible therefore rests on the auditor's judgement. The auditor's stated reason, in the auditor's own words: ${reason}`,
        },
        review: { decision: null, reason: null, at: null },
        external_status: "not_accused",
        accusation_id: null,
        promoted: true,
        missing_elements: c.missing_elements,
        promotion: { promoted_by: body.promoted_by, reason: body.reason, at, case_fingerprint: c.case_fingerprint },
      });
      setState(hypothesisId, c.person_id, "READY_FOR_REVIEW");
      return { notice: "Promotion recorded, provisionally: the next export re-checks the case against the live evidence." };
    },
    async revokePromotion(hypothesisId, body) {
      const c = snapshot.candidates?.find((x) => x.hypothesis_id === hypothesisId && x.person_id === body.person_id);
      if (!c?.promotion) fail(409, "not_promoted", "This case is not promoted.");
      if (!body.reason.trim()) fail(400, "reason_required", "A reason is required.");
      c!.promotion = null;
      c!.promoted = false;
      snapshot.findings = snapshot.findings.filter((f) => !(f.hypothesis_id === hypothesisId && f.person_id === body.person_id));
      setState(hypothesisId, body.person_id, "SUSPICION");
    },
    async engine() {
      // Sample figures for the mock board only.
      return {
        engine: "ClickHouse (chDB embedded, mock data)",
        version: null,
        tables: [{ name: "ledger_lines", rows: snapshot.stage0.ledger_lines ?? 0, bytes: 0 }],
        queries: { count: 0, total_ms: 0, slowest: [] },
        ledger_lines: snapshot.stage0.ledger_lines ?? null,
      };
    },
    async schemeBrief(scheme) {
      return MOCK_BRIEFS[scheme] ?? null;
    },
    async briefing(hypothesisId) {
      return mockBriefing(snapshot, hypothesisId);
    },
    // Task 67: a short silent wav, so the players can be tried offline.
    async briefingAudio() {
      return silentWav(1.5);
    },
    async alertAudio() {
      return silentWav(0.6);
    },
    async sayAudio() {
      return silentWav(0.6);
    },
    async voiceSaid() {
      return { said: [], available: true };
    },
    // Task 69: the sample board has no loop; the slip is answered like the server would, and nothing is bought.
    async operatorRequest(entryId, reason) {
      return { inbox_id: `mock-${Date.now().toString(16)}`, at: new Date().toISOString(), dataset: snapshot.dataset, entry_id: entryId, reason, by: "human-desk", units: 1 };
    },
    async askAudio(hypothesisId) {
      const b = mockBriefing(snapshot, hypothesisId);
      const cite = b.deterministic.documents[0]?.document_id;
      const question = "Who changed the bank account?";
      return {
        transcript: question,
        answer: { question, decision_refused: false, answer: cite ? [{ text: "Sample answer.", cites: [cite] }] : [], ai_label: b.ai_label },
      };
    },
    async askCase(hypothesisId, question) {
      const b = mockBriefing(snapshot, hypothesisId);
      const cite = b.deterministic.documents[0]?.document_id;
      return {
        question,
        decision_refused: /should (i|we)|guilty|recommend|decide/i.test(question),
        answer: cite ? [{ text: "Sample answer from the case's documents.", cites: [cite] }] : [],
        ai_label: b.ai_label,
      };
    },
    async researchLookup(description) {
      // The server's firewall, reduced: a word of a name on the board, or an identifying number, blocks it.
      const text = description.replace(/\s+/g, " ").trim();
      if (!text || text.length > 300) fail(422, "invalid_request", "Describe the pattern in 1 to 300 characters.");
      const names = [snapshot.labels.company, ...snapshot.nodes.map((n) => n.label ?? "")]
        .flatMap((l) => l.toLowerCase().split(/[^a-z]+/))
        .filter((w) => w.length > 3 && !["supply", "staffing", "realty", "freight", "tooling", "employee"].includes(w));
      if (text.toLowerCase().split(/[^a-z]+/).some((w) => names.includes(w))) {
        fail(400, "unsafe_query", "query contains a name from the case; describe the finding generically. Nothing was searched.", {
          rule: "case_name",
        });
      }
      if (/\d{4,}/.test(text) && !/\b(19|20)\d\d\b/.test(text)) {
        fail(400, "unsafe_query", "query contains a number that could identify something. Nothing was searched.", { rule: "number" });
      }
      return {
        query: `${text} fraud scheme red flags`,
        check: { result: "passed", rule: null },
        cached: false,
        results: [
          {
            title: "Sample result (mock data, nothing was searched)",
            url: "https://example.org/sample",
            snippet: "The mock backend does not search the web. A live backend answers with up to five sources here.",
          },
        ],
        summary: null,
        notice: "Mock data: nothing was searched. A live lookup changes no case and no one's status.",
      };
    },
    documentUrl: () => null,
    async fetchDocument(viewUrl) {
      const file = MOCK_FILES[viewUrl];
      if (!file) throw new Error("This file is not part of the sample data.");
      return new Blob([file.body], { type: file.type });
    },
  };
}
