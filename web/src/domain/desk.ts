/**
 * Task 69: "/desk", the night-shift desk. A game layer over the real review: every rule here is review
 * discipline (read the three elements, read who is cleared, read the exact words, tick every review note)
 * and every consequential action stays the board's real call. These functions are pure: the stack, the
 * exhibits and the closed tray come from the snapshot; only per-reviewer progress (lamps, times, slips)
 * comes from the browser tab, and it never stands in for a server state.
 */
import type { Evidence, Finding, Hypothesis, Snapshot } from "./contract";
import { isToolEcho } from "./operator";
import { isSendBlocked, nextBatch, sendNote, type SendNote } from "./view";

export type ExhibitKey = "ex1" | "ex2" | "ex3";
export type LampKey = ExhibitKey | "blame" | "words";
export const LAMPS: LampKey[] = ["ex1", "ex2", "ex3", "blame", "words"];
/** How long a sheet must be open before its lamp lights. */
export const INSPECT_MS = 2000;

export const LAMP_LABEL: Record<LampKey, string> = {
  ex1: "EX-1 Contradiction",
  ex2: "EX-2 Gain",
  ex3: "EX-3 Knowledge",
  blame: "Who is not to blame",
  words: "The exact words",
};

/** The element labels the backend writes at the start of an evidence summary ("Contradiction (…"). */
const ELEMENT_LABEL: Record<ExhibitKey, string> = { ex1: "Contradiction", ex2: "Own benefit", ex3: "Knowledge" };

export interface Exhibit {
  key: ExhibitKey;
  label: string;
  /** The strongest evidence item of this element (same rule as the server's briefing), or null. */
  evidence: Evidence | null;
  documentId: string | null;
  quote: string | null;
  /** Further items of the same element. */
  more: number;
}

/** The strongest item per element, preferring one that names the person (auditclue/briefing.py, same rule). */
export function exhibits(hypothesis: Hypothesis | undefined, personName: string | null, sample = false): Exhibit[] {
  const all = hypothesis?.supporting_evidence ?? [];
  // The sample data (mock backend only) has no element labels: its documents stand in, in order.
  const docs = all.filter((e) => e.source === "document" && e.ref?.document_id);
  const labelled = all.some((e) => Object.values(ELEMENT_LABEL).some((l) => (e.summary ?? "").startsWith(`${l} (`)));
  return (Object.keys(ELEMENT_LABEL) as ExhibitKey[]).map((key, i) => {
    const label = ELEMENT_LABEL[key];
    let items = sample && !labelled ? docs.slice(i, i + 1) : all.filter((e) => (e.summary ?? "").startsWith(`${label} (`));
    if (personName) {
      const own = items.filter((e) => e.summary.includes(personName));
      if (own.length) items = own;
    }
    items = [...items].sort((a, b) => (b.level ?? 0) - (a.level ?? 0));
    const best = items[0] ?? null;
    const ref = best?.ref ?? null;
    return {
      key,
      label: LAMP_LABEL[key],
      evidence: best,
      documentId: ref?.document_id ?? null,
      quote: ref ? (ref.quote ?? ref.passage ?? ref.document_value ?? null) : null,
      more: Math.max(0, items.length - 1),
    };
  });
}

export interface DeskFile {
  finding: Finding;
  hypothesis: Hypothesis | undefined;
  /** Already approved (on the board or an earlier stamp): only the code and the authorisation remain. */
  approved: boolean;
  amount: number;
}

const scale = (f: Finding, h: Hypothesis | undefined) =>
  f.severity?.documented_amount ?? f.suspected_exposure ?? h?.severity.suspected_exposure ?? 0;

/**
 * The files waiting for the human: ready findings nobody has decided (or approved but not authorised),
 * largest scale first; a file put back with "not yet" goes to the bottom, in the order it was put back.
 */
export function deskStack(snapshot: Snapshot, deferred: readonly string[] = []): DeskFile[] {
  const batch = new Set(nextBatch(snapshot).map((f) => f.finding_id));
  const files = snapshot.findings
    .filter((f) => {
      if (f.external_status === "accused" || isSendBlocked(f)) return false;
      if (batch.has(f.finding_id)) return true;
      return f.verification_status === "passed" && f.review.decision == null && !f.authorization;
    })
    .map((f) => {
      const h = snapshot.hypotheses.find((x) => x.hypothesis_id === f.hypothesis_id);
      return { finding: f, hypothesis: h, approved: batch.has(f.finding_id), amount: scale(f, h) };
    });
  const rank = (id: string) => {
    const i = deferred.lastIndexOf(id);
    return i < 0 ? -1 : i;
  };
  return files.sort(
    (a, b) =>
      rank(a.finding.finding_id) - rank(b.finding.finding_id) ||
      b.amount - a.amount ||
      a.finding.finding_id.localeCompare(b.finding.finding_id),
  );
}

export interface ClosedFile {
  finding: Finding;
  /** waiting: authorised, the loop has not sent it; sent; blocked: outcome unknown; stale: text changed. */
  state: "waiting" | "sent" | "blocked" | "stale" | "withdrawn";
  note: SendNote | null;
}

/** The closed tray: every finding the human has authorised, with the real send state of the snapshot. */
export function closedTray(snapshot: Snapshot): ClosedFile[] {
  return snapshot.findings
    .filter((f) => f.authorization || f.external_status !== "not_accused" || isSendBlocked(f) || f.authorization_stale)
    .map((f) => {
      const note = sendNote(f);
      const state: ClosedFile["state"] =
        note?.kind === "blocked"
          ? "blocked"
          : note?.kind === "stale"
            ? "stale"
            : f.external_status === "accused"
              ? "sent"
              : f.external_status === "withdrawn" && !f.authorization
                ? "withdrawn"
                : "waiting";
      return { finding: f, state, note };
    })
    .sort((a, b) => Number(!a.note) - Number(!b.note)); // what needs the human again comes first
}

export const CLOSED_TEXT: Record<ClosedFile["state"], string> = {
  waiting: "Authorised · your partner sends it",
  sent: "Sent to the organiser",
  blocked: "Send outcome unknown · blocked",
  stale: "The approved text has changed · approve the current text again",
  withdrawn: "Withdrawn",
};

/** Candidates that need a promotion decision: the board handles them, the desk only counts them. */
export const boardCandidates = (snapshot: Snapshot) =>
  (snapshot.candidates ?? []).filter((c) => c.status === "strong_candidate" && !c.promoted).length;

// ---- per-reviewer progress (sessionStorage) ----

export interface FileProgress {
  /** Lamps lit for this finding's current text. */
  lamps: Partial<Record<LampKey, boolean>>;
  /** Review notes ticked (by their text). */
  ticked: string[];
  /** First time the file was on the desk (ms epoch). */
  startedAt: number | null;
}

export interface Shift {
  startedAt: number;
  /** Units spent when the shift started, so the report counts this shift's units. */
  startUnits: number;
  /** Keyed by `${finding_id}:${fingerprint}`: a changed text starts with dark lamps. */
  files: Record<string, FileProgress>;
  deferred: string[];
  slips: number;
  /** Stamps that the server confirmed (the authorisation was in the snapshot). */
  closed: { findingId: string; ms: number; at: number }[];
  /** Requisition slips the server accepted (202): each asks the loop for one unit. */
  requisitions: Requisition[];
}

export interface Requisition {
  inboxId: string;
  entryId: string;
  reason: string;
  at: number;
}

export const newShift = (now: number, units: number): Shift => ({
  startedAt: now,
  startUnits: units,
  files: {},
  deferred: [],
  slips: 0,
  closed: [],
  requisitions: [],
});

export const progressKey = (f: Pick<Finding, "finding_id" | "fingerprint">) => `${f.finding_id}:${f.fingerprint ?? "-"}`;

export const emptyProgress = (): FileProgress => ({ lamps: {}, ticked: [], startedAt: null });

export function progressOf(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">): FileProgress {
  return shift.files[progressKey(f)] ?? emptyProgress();
}

function withProgress(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">, next: (p: FileProgress) => FileProgress): Shift {
  const key = progressKey(f);
  return { ...shift, files: { ...shift.files, [key]: next(shift.files[key] ?? emptyProgress()) } };
}

/**
 * A lamp lights only when its sheet was open long enough (and, for an exhibit, the sheet was the
 * document itself, with the cited place scrolled into view by the viewer).
 */
export function lightLamp(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">, lamp: LampKey, openMs: number): Shift {
  if (openMs < INSPECT_MS) return shift;
  if (progressOf(shift, f).lamps[lamp]) return shift;
  return withProgress(shift, f, (p) => ({ ...p, lamps: { ...p.lamps, [lamp]: true } }));
}

export function toggleNote(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">, note: string): Shift {
  return withProgress(shift, f, (p) => ({
    ...p,
    ticked: p.ticked.includes(note) ? p.ticked.filter((n) => n !== note) : [...p.ticked, note],
  }));
}

export function startFile(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">, now: number): Shift {
  if (progressOf(shift, f).startedAt != null) return shift;
  return withProgress(shift, f, (p) => ({ ...p, startedAt: now }));
}

export interface Lock {
  locked: boolean;
  /** Lamps still dark, in table order. */
  dark: LampKey[];
  /** Review notes not ticked yet. */
  unticked: string[];
  /** Exhibits without a document: the file cannot be stamped on the desk at all. */
  missing: ExhibitKey[];
}

/** ACCUSE stays locked until all five lamps are lit and every review note is ticked. */
export function lockState(progress: FileProgress, notes: readonly string[], exs: readonly Exhibit[]): Lock {
  const missing = exs.filter((e) => !e.evidence).map((e) => e.key);
  const dark = LAMPS.filter((l) => !progress.lamps[l]);
  const unticked = notes.filter((n) => !progress.ticked.includes(n));
  return { locked: dark.length > 0 || unticked.length > 0 || missing.length > 0, dark, unticked, missing };
}

const SHORT: Record<LampKey, string> = {
  ex1: "EX-1",
  ex2: "EX-2",
  ex3: "EX-3",
  blame: "who is not to blame",
  words: "the exact words",
};

/** The review exception for an early stamp: numbered, plain, names what is unread. */
export function slipText(number: number, lock: Lock): string {
  const n = String(number).padStart(2, "0");
  if (lock.missing.length) {
    const list = lock.missing.map((k) => SHORT[k]);
    return `Exception ${n}: ${list.join(" and ")} ${list.length > 1 ? "have" : "has"} no document in this file. Hold it for the board.`;
  }
  if (lock.dark.length) {
    const list = lock.dark.map((k) => SHORT[k]);
    const words = list.length > 1 ? `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}` : list[0];
    return `Exception ${n}: you have not read ${words}. Nobody gets stamped on a hunch.`;
  }
  const k = lock.unticked.length;
  return `Exception ${n}: ${k} review note${k === 1 ? "" : "s"} not ticked. Read the note, then tick it.`;
}

/** An early stamp: counted, and the slip it earns. A stamp on an unlocked file is no slip. */
export function tryStamp(shift: Shift, lock: Lock): { shift: Shift; slip: string | null } {
  if (!lock.locked) return { shift, slip: null };
  const next = { ...shift, slips: shift.slips + 1 };
  return { shift: next, slip: slipText(next.slips, lock) };
}

export function deferFile(shift: Shift, findingId: string): Shift {
  return { ...shift, deferred: [...shift.deferred.filter((id) => id !== findingId), findingId] };
}

/** Records a stamp once the server has confirmed it (the snapshot carries the authorisation). */
export function recordClosed(shift: Shift, f: Pick<Finding, "finding_id" | "fingerprint">, now: number): Shift {
  if (shift.closed.some((c) => c.findingId === f.finding_id)) return shift;
  const started = progressOf(shift, f).startedAt ?? now;
  return { ...shift, closed: [...shift.closed, { findingId: f.finding_id, ms: Math.max(0, now - started), at: now }] };
}

export interface ShiftReport {
  closed: number;
  /** Average time per closed file, in seconds (null when none closed). */
  secondsPerFile: number | null;
  timesSeconds: number[];
  /** Lamps lit this shift (all files). */
  inspected: number;
  slips: number;
  units: number;
  unitsPerClosed: number | null;
  requisitions: number;
  wrongful: string;
}

export function shiftReport(shift: Shift, unitsNow: number): ShiftReport {
  const times = shift.closed.map((c) => Math.round(c.ms / 1000));
  const units = Math.max(0, unitsNow - shift.startUnits);
  return {
    closed: shift.closed.length,
    secondsPerFile: times.length ? Math.round(times.reduce((a, b) => a + b, 0) / times.length) : null,
    timesSeconds: times,
    inspected: Object.values(shift.files).reduce((n, p) => n + Object.values(p.lamps).filter(Boolean).length, 0),
    slips: shift.slips,
    units,
    unitsPerClosed: shift.closed.length ? Math.round((10 * units) / shift.closed.length) / 10 : null,
    requisitions: (shift.requisitions ?? []).length,
    wrongful: "unknown until the organiser reports",
  };
}

/** "1:05" / "12:03:09" for the countdown and per-file times. */
export function clockText(totalSeconds: number): string {
  const s = Math.max(0, Math.round(totalSeconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** Parses a stored shift; anything malformed starts a new one. */
export function parseShift(raw: string | null, now: number, units: number): Shift {
  if (!raw) return newShift(now, units);
  try {
    const s = JSON.parse(raw) as Partial<Shift>;
    if (typeof s.startedAt !== "number" || typeof s.files !== "object" || !s.files) return newShift(now, units);
    return {
      startedAt: s.startedAt,
      startUnits: typeof s.startUnits === "number" ? s.startUnits : units,
      files: s.files as Shift["files"],
      deferred: Array.isArray(s.deferred) ? s.deferred.map(String) : [],
      slips: typeof s.slips === "number" ? s.slips : 0,
      closed: Array.isArray(s.closed) ? (s.closed as Shift["closed"]) : [],
      requisitions: Array.isArray(s.requisitions) ? (s.requisitions as Requisition[]) : [],
    };
  } catch {
    return newShift(now, units);
  }
}

/** The partner line: the operating agent's latest note, else a quiet line. Speech only, never an approval. */
export function partnerLine(snapshot: Snapshot): string {
  // Task 75: skip the MCP server's tool echoes ("agent tell_note: queued note …"); show what the agent said.
  const notes = (snapshot.notes ?? []).filter((n) => n.by === "agent" && !isToolEcho(n.text));
  const last = notes[notes.length - 1];
  return last ? last.text : "out pulling files; no note on the desk yet.";
}

// ---- the partner's tray (task 69 addition A): requests before and after they are bought ----

/** The loop's tiers in plain words (auditclue/selector.py TIER_NAMES; MANUAL: asked by a human). */
export const TIER_WORDS: Record<string, string> = {
  T1: "where two signals meet",
  T2: "one strong signal",
  T3: "closing a gap in a case",
  T4: "payee sweep",
  T5: "remaining single signals",
  T_COVER: "a blind look for coverage",
  MANUAL: "asked by a person",
};

export const tierWords = (tier: string | null | undefined) => (tier ? (TIER_WORDS[tier] ?? tier.replaceAll("_", " ")) : "");

export interface QueuedSlip {
  entryId: string;
  tier: string;
  why: string;
}

export interface PulledSlip {
  requestId: string;
  entryIds: string[];
  reason: string;
  units: number;
  /** What came back: one line per document (file name and status), or none. */
  returned: { documentId: string | null; label: string; status: string }[];
}

/** The next planned requests, before they are bought (the loop's plan; each is one unit). */
export function queuedSlips(plan: readonly { entry_id: string; tier: string; why: string }[] | null | undefined, limit = 6): QueuedSlip[] {
  return (plan ?? []).slice(0, limit).map((p) => ({ entryId: p.entry_id, tier: p.tier, why: p.why }));
}

/** The last bought requests, newest first, with the documents each returned. */
export function pulledSlips(snapshot: Snapshot, limit = 4): PulledSlip[] {
  const requests = [...(snapshot.requests ?? [])].filter((r) => r.charged || r.units > 0);
  return requests
    .slice(-limit)
    .reverse()
    .map((r) => ({
      requestId: r.request_id,
      entryIds: r.entry_ids,
      reason: r.selection_reason,
      units: r.units,
      returned: snapshot.documents
        .filter((d) => d.request_id === r.request_id)
        .map((d) => ({
          documentId: d.document_id,
          label: (d.filename ?? d.document_id ?? "document").replace(/^doc-[0-9a-f]{20}__/, ""),
          status: d.status,
        })),
    }));
}

// ---- the requisition slip (task 69 addition B): one document, one reason, one unit ----

export const REASON_MIN = 15;
export const REASON_MAX = 200;
const ENTRY_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/;

export const oneLine = (text: string) => text.split(/\s+/).filter(Boolean).join(" ");

/** Why a slip cannot go (same rules as POST /operator/request), or null. */
export function requisitionProblem(entryId: string, reason: string): string | null {
  if (!ENTRY_ID.test(entryId.trim())) return "Name the entry (a ledger entry id such as GJ-2025-0001234).";
  const r = oneLine(reason);
  if (r.length < REASON_MIN) return "No reason, no document.";
  if (r.length > REASON_MAX) return `Keep the reason to one line of at most ${REASON_MAX} characters.`;
  return null;
}

/** The plain line shown before a slip is sent; on the Final it names the dataset and the units left. */
export function requisitionConfirmation(entryId: string, reason: string, dataset: string, profile: string, unitsLeft: number | null): string {
  const base = `This asks the running loop to buy 1 unit: ${entryId.trim()}. Reason: ${oneLine(reason)}`;
  return profile === "final"
    ? `${base} Dataset: ${dataset} (FINAL, a real unit; ${unitsLeft ?? "unknown"} units left).`
    : `${base} Dataset: ${dataset}.`;
}

/** The entries of the file on the desk that have no document yet (the slip's picker). */
export function entriesWithoutDocument(snapshot: Snapshot, finding: Finding | null, hypothesis: Hypothesis | undefined): string[] {
  if (!finding) return [];
  const ids = [...new Set([...(finding.accusation.transaction_ids ?? []), ...(hypothesis?.entry_ids ?? [])])];
  const withDoc = new Set(snapshot.documents.filter((d) => d.status !== "unavailable").map((d) => d.entry_id));
  return ids.filter((id) => !withDoc.has(id));
}

export interface RequisitionView {
  req: Requisition;
  state: "requested" | "acknowledged" | "pulled";
  returned: PulledSlip["returned"];
}

/**
 * Where a slip is: "requested" while the loop's inbox still lists it (or no status is known yet), "acknowledged"
 * once the loop took it, "pulled" once the snapshot carries a request for that entry with the slip's reason.
 */
export function requisitionViews(snapshot: Snapshot, reqs: readonly Requisition[], pendingIds: readonly string[] | null): RequisitionView[] {
  return [...reqs].reverse().map((req) => {
    const bought = [...(snapshot.requests ?? [])]
      .reverse()
      .find((r) => r.entry_ids.includes(req.entryId) && oneLine(r.selection_reason ?? "").includes(oneLine(req.reason)));
    if (bought) {
      const returned = snapshot.documents
        .filter((d) => d.request_id === bought.request_id)
        .map((d) => ({ documentId: d.document_id, label: (d.filename ?? d.document_id ?? "document").replace(/^doc-[0-9a-f]{20}__/, ""), status: d.status }));
      return { req, state: "pulled" as const, returned };
    }
    const waiting = pendingIds === null || pendingIds.includes(req.inboxId);
    return { req, state: waiting ? ("requested" as const) : ("acknowledged" as const), returned: [] };
  });
}
