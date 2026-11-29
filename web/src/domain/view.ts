import type { Accusation, Edge, Finding, GraphNode, HiddenLink, Hypothesis, Ref, RunEvent, Snapshot, State } from "./contract";

// Display helpers. Nothing here computes scores, severity or states: it only
// arranges what the snapshot and the run log already say.

export interface StateStyle {
  label: string;
  glyph: string;
  bg: string;
  fg: string;
  borderStyle: "solid" | "dashed";
  border: string;
  strike: boolean;
}

const STATES: Record<State, StateStyle> = {
  UNFLAGGED: { label: "Unflagged", glyph: "○", bg: "transparent", fg: "var(--ink3)", borderStyle: "solid", border: "var(--line2)", strike: false },
  SUSPICION: { label: "Suspicion", glyph: "◇", bg: "transparent", fg: "var(--amber)", borderStyle: "dashed", border: "var(--amber-line)", strike: false },
  EVIDENCE_REQUESTED: { label: "Evidence requested", glyph: "◐", bg: "var(--amber-bg)", fg: "var(--amber)", borderStyle: "solid", border: "var(--amber-line)", strike: false },
  READY_FOR_REVIEW: { label: "Ready for review", glyph: "◆", bg: "var(--amber-fill)", fg: "var(--on-amber)", borderStyle: "solid", border: "var(--amber-fill)", strike: false },
  APPROVED_FOR_SUBMISSION: { label: "Approved for submission", glyph: "▲", bg: "var(--orange)", fg: "var(--on-orange)", borderStyle: "solid", border: "var(--orange)", strike: false },
  ACCUSED: { label: "Accused", glyph: "■", bg: "var(--red)", fg: "var(--on-red)", borderStyle: "solid", border: "var(--red)", strike: false },
  CLEARED_FOR_HYPOTHESIS: { label: "Cleared for hypothesis", glyph: "✓", bg: "transparent", fg: "var(--green)", borderStyle: "solid", border: "var(--green)", strike: false },
  WITHDRAWN: { label: "Withdrawn", glyph: "⊘", bg: "transparent", fg: "var(--ink3)", borderStyle: "solid", border: "var(--line2)", strike: true },
};

/** Unknown states are shown as plain text rather than hidden. */
export function stateStyle(state: string): StateStyle {
  return STATES[state as State] ?? { ...STATES.UNFLAGGED, label: humanize(state) };
}

/** Line colour for a link or card border in a given state. */
export function stateLine(state: string): string {
  const s = stateStyle(state);
  // Only the solid fills are strong enough to read as a line.
  return s.bg === "transparent" || state === "EVIDENCE_REQUESTED" ? s.border : s.bg;
}

export const humanize = (value: string) => value.replaceAll("_", " ");

export function money(amount: number | null | undefined, currency = "USD", cents = false): string {
  if (amount == null) return "—";
  const digits = { minimumFractionDigits: cents ? 2 : 0, maximumFractionDigits: cents ? 2 : 0 };
  try {
    return new Intl.NumberFormat("en-US", { style: "currency", currency, ...digits }).format(amount);
  } catch {
    // Not an ISO 4217 code: show the number and the label as given, rather than crash the board.
    return `${new Intl.NumberFormat("en-US", digits).format(amount)} ${currency}`;
  }
}

const plural = (n: number, word: string, many = `${word}s`) => `${n} ${n === 1 ? word : many}`;

export function formatRef(ref: Ref | null | undefined): string {
  if (!ref) return "";
  const page = ref.page != null ? `page ${ref.page}` : null;
  const parts: (string | null | undefined)[] =
    ref.type === "field"
      ? [ref.document_id, page, ref.field && `field ${humanize(ref.field)}`]
      : ref.type === "passage"
        ? [ref.file, page, ref.passage && `“${ref.passage}”`]
        : ref.type === "entries"
          ? [plural(ref.entry_ids?.length ?? 0, "entry", "entries")]
          : [ref.file, ref.row != null ? `row ${ref.row}` : null, ref.note];
  return parts.filter(Boolean).join(" · ");
}

/**
 * What the next accusation batch may contain (API_CONTRACT.md, "For the frontend" 2): approved, not
 * accused, and not already authorised.
 */
export function nextBatch(snapshot: Snapshot) {
  // Task 61: a person whose earlier send has an unknown outcome is never offered for authorisation.
  return snapshot.findings.filter(
    (f) => f.review.decision === "approved" && f.external_status !== "accused" && !f.authorization && !isSendBlocked(f),
  );
}

// Task 61 (API_CONTRACT.md "Additions 2026-11-29 (task 56)"): why a finding is not sent.

export const SEND_BLOCKED_TEXT = "Send outcome unknown — blocked until the organiser's list confirms it";
export const AUTHORIZATION_STALE_TEXT = "The approved text has changed — approve the current text again";
export const WAITING_TEXT = "Authorized — waiting to send";
export const WAITING_HINT =
  "The running loop sends it within seconds; if this stays for more than a minute, look at the loop's terminal.";

/** No sender sends this person until GET /accuse settles the earlier attempt. */
export const isSendBlocked = (f: Finding) => !!f.send_blocked && f.external_status !== "accused";

/**
 * An authorisation for an earlier text: shown until the current text is approved (or authorised) again.
 * The contract never sets it on an accused or withdrawn finding; the board checks that too.
 */
export const isAuthorizationStale = (f: Finding) =>
  !!f.authorization_stale &&
  f.external_status === "not_accused" &&
  !f.authorization &&
  f.review.decision !== "approved" &&
  !isSendBlocked(f);

/** Authorised, not sent, and nothing stops the loop from sending it. */
export const isWaitingToSend = (f: Finding) => !!f.authorization && f.external_status !== "accused" && !isSendBlocked(f);

export interface SendNote {
  kind: "blocked" | "stale";
  title: string;
  reason: string;
  since: string | null;
}

/** The warning a finding carries on its card, the tray and the case list; null when none applies. */
export function sendNote(f: Finding): SendNote | null {
  if (isSendBlocked(f)) {
    return { kind: "blocked", title: SEND_BLOCKED_TEXT, reason: f.send_blocked!.reason, since: f.send_blocked!.since ?? null };
  }
  if (isAuthorizationStale(f)) {
    return {
      kind: "stale",
      title: AUTHORIZATION_STALE_TEXT,
      reason: f.authorization_stale!.reason,
      since: f.authorization_stale!.since ?? null,
    };
  }
  return null;
}

export interface SendCounts {
  /** Approved, not authorised: the next batch. */
  approved: number;
  /** Authorised; the running loop sends it. */
  waiting: number;
  /** An earlier send's outcome is unknown; nobody sends it until the organisers' list settles it. */
  blocked: number;
  sent: number;
  withdrawn: number;
  failed: number;
}

/** The header's counts, from accusation status (sent, withdrawn, failed) and the findings' send state. */
export function sendCounts(snapshot: Snapshot): SendCounts {
  const status = (s: Accusation["status"]) => snapshot.accusations.filter((a) => a.status === s).length;
  return {
    approved: nextBatch(snapshot).length,
    waiting: snapshot.findings.filter(isWaitingToSend).length,
    blocked: snapshot.findings.filter(isSendBlocked).length,
    sent: status("sent"),
    withdrawn: status("withdrawn"),
    failed: status("failed"),
  };
}

/**
 * "1 sent · 1 withdrawn · 1 failed", by accusation status: only the parts that apply; null when nothing
 * went out. An unknown outcome is not a status here: the tray button names it.
 */
export function sentSummary(c: SendCounts): string | null {
  if (!c.sent && !c.withdrawn && !c.failed) return null;
  return [`${c.sent} sent`, c.withdrawn ? `${c.withdrawn} withdrawn` : null, c.failed ? `${c.failed} failed` : null]
    .filter(Boolean)
    .join(" · ");
}

/** The tray button: what the auditor can do next, else what is in flight, else what went out. */
export function trayLabel(c: SendCounts): { text: string; enabled: boolean } {
  if (c.approved) return { text: `Authorize ${c.approved} approved…`, enabled: true };
  // Both at once: short, so the header still fits at 1280 px.
  if (c.waiting && c.blocked) return { text: `${c.waiting} waiting · ${c.blocked} outcome unknown`, enabled: true };
  if (c.waiting) return { text: `${c.waiting} authorized · waiting to send`, enabled: true };
  if (c.blocked) return { text: `${c.blocked} send outcome unknown`, enabled: true };
  if (c.sent || c.withdrawn || c.failed) return { text: `Sent accusations · ${sentSummary(c)}`, enabled: true };
  return { text: "Nothing to send", enabled: false };
}

export interface DecisionOffers {
  /** The decision is made (or out of the reviewer's hands): the status box replaces the buttons. */
  done: boolean;
  approve: boolean;
  reject: boolean;
  /** In the next batch the tray authorises. */
  authorize: boolean;
}

/** Which actions the decision box and the tray offer for a finding. */
export function decisionOffers(snapshot: Snapshot, f: Finding, readOnly: boolean): DecisionOffers {
  const sent = f.external_status === "accused";
  const blocked = isSendBlocked(f);
  const decision = f.review.decision;
  const canReview = f.verification_status === "passed" && !readOnly;
  const done = sent || blocked || decision != null;
  // Approved but not sent: rejecting it still stops it. Not while an earlier send's outcome is unknown:
  // it may already stand at the organisers, and a rejection would not recall it.
  const reconsider = decision === "approved" && !sent && !blocked && canReview;
  return {
    done,
    approve: !done && canReview,
    reject: (!done && canReview) || reconsider,
    authorize: nextBatch(snapshot).includes(f),
  };
}

export interface LinkLabel {
  /** declared: on the register; hidden: register checked, not on it; unchecked: not checked. */
  kind: "declared" | "hidden" | "unchecked";
  text: string;
  /** A declaration filed after the first entry clears no one. */
  late: boolean;
}

/**
 * How a person–subject link reads (API_CONTRACT.md 0.3, tri-state `declared`). Only `declared: false`
 * is "hidden"; an absent `declared` was never checked and is never called hidden.
 */
export function linkLabel(link: HiddenLink): LinkLabel {
  const type = humanize(link.type);
  if (link.declared === true) {
    const timing =
      link.declared_late === true ? " · late" : link.declared_late == null ? " · timing not determinable" : "";
    return {
      kind: "declared",
      text: `${type}: declared on ${link.declared_on ?? "an unknown date"}${timing}`,
      late: link.declared_late === true,
    };
  }
  if (link.declared === false) return { kind: "hidden", text: `⚑ Hidden link: ${type}`, late: false };
  return { kind: "unchecked", text: `${type}: not checked against the disclosures register`, late: false };
}

export function roleLines(roles: Edge["roles"]): string[] {
  const lines: string[] = [];
  for (const role of ["preparer", "approver", "beneficiary"] as const) {
    if (roles[role] > 0) lines.push(`${role} of ${plural(roles[role], "entry", "entries")}`);
  }
  if (roles.interested_party) lines.push("interested party");
  return lines;
}

export function findNode(snapshot: Snapshot, id: string | null | undefined): GraphNode | undefined {
  if (!id) return undefined;
  return snapshot.nodes.find((n) => n.node_id === id || n.person_id === id || n.subject_id === id);
}

export interface RankItem {
  n: number;
  id: string;
  name: string | null;
  active: boolean;
  move: string;
}

export interface StepCard {
  n: number;
  kind: "request" | "control" | "rejected" | "limited" | "queued";
  hypothesisIds: string[];
  entryIds: string[];
  reason: string;
  units: number;
  cacheHit: boolean;
  banner: string | null;
  docs: { id: string; status: string }[];
  comparison: {
    field: string;
    ledger: string;
    document: string;
    verdict: string;
    tone: "bad" | "good" | "neutral";
  } | null;
  points: { before: number; after: number } | null;
  state: { from: string; to: string } | null;
  before: RankItem[];
  after: RankItem[];
}

type Loose = Record<string, unknown>;
const list = <T,>(value: unknown): T[] => (Array.isArray(value) ? (value as T[]) : []);
const text = (value: unknown): string => (typeof value === "string" ? value : "");

/**
 * One card per request the run made: paid, rejected, or held back by a rate limit
 * and still queued. Built from the run log (contract §3).
 */
export function buildSteps(runlog: RunEvent[], snapshot: Snapshot): StepCard[] {
  const byStep = new Map<number, RunEvent[]>();
  for (const event of runlog) {
    if (typeof event.step !== "number") continue;
    byStep.set(event.step, [...(byStep.get(event.step) ?? []), event]);
  }

  const evidenceKind = new Map<string, string>();
  for (const h of snapshot.hypotheses ?? []) {
    for (const e of [...(h.supporting_evidence ?? []), ...(h.counter_evidence ?? [])]) {
      evidenceKind.set(e.evidence_id, e.kind);
    }
  }
  const subjectOf = (hypothesisId: string) => {
    const h = snapshot.hypotheses?.find((x) => x.hypothesis_id === hypothesisId);
    return h ? (findNode(snapshot, h.subject_id)?.label ?? null) : null;
  };
  const rankingAt = (step: number) =>
    list<Loose>(byStep.get(step)?.find((e) => e.type === "ranking")?.top).map((r) => text(r.hypothesis_id));

  const cards: StepCard[] = [];
  for (const n of [...byStep.keys()].sort((a, b) => a - b)) {
    const events = byStep.get(n) ?? [];
    const find = (type: string) => events.find((e) => e.type === type);
    const request = find("request");
    const rejected = find("pbc_rejected");
    const limited = find("rate_limited");
    const base = request ?? rejected ?? limited;
    if (!base) continue;
    const unreadable = find("extraction_failed");
    const retry = typeof limited?.retry_after_s === "number" ? ` · retry after ${limited.retry_after_s} s` : "";

    const kind: StepCard["kind"] = request
      ? request.is_control
        ? "control"
        : limited
          ? "limited"
          : "request"
      : rejected
        ? "rejected"
        : "queued";
    const banner =
      kind === "queued"
        ? `Rate limited by the organisers · request queued, not sent${retry} · 0 units charged`
        : kind === "rejected"
          ? `Request rejected by the organisers · ${humanize(text(rejected!.reason) || text(rejected!.code))} · 0 units charged`
          : unreadable
            ? `Document unreadable · ${text(unreadable.document_id) || text(unreadable.entry_id)} · recorded as a gap`
            : limited
              ? "Rate limited by the organisers · retried"
              : null;

    const documents = find("documents");
    const docs = [
      ...list<Loose>(documents?.served).map((d) => {
        const id = text(d.document_id);
        const known = snapshot.documents?.find((x) => x.document_id === id);
        return { id, status: known?.status ?? "served" };
      }),
      ...list<Loose>(documents?.unavailable).map((d) => ({
        id: text(d.entry_id),
        status: text(d.status) || "unavailable",
      })),
    ];

    const comparison = find("comparison");
    const field = list<Loose>(comparison?.fields)[0];
    const kinds = list<string>(comparison?.evidence_ids).map((id) => evidenceKind.get(id));
    const tone = kinds.includes("supporting") ? "bad" : kinds.includes("counter") ? "good" : "neutral";

    const change =
      events.find((e) => e.type === "state_change" && typeof e.evidence_points_after === "number") ??
      find("state_change");
    // A queued request has no request event yet; its hypotheses are the ones it moved.
    const hypothesisIds =
      kind === "queued"
        ? events.filter((e) => e.type === "state_change").map((e) => text(e.hypothesis_id))
        : list<string>(base.hypothesis_ids);
    const active = new Set([...hypothesisIds, text(change?.hypothesis_id)]);

    const before = rankingAt(n);
    const after = rankingAt(n + 1);
    const rank = (ids: string[], other: string[] | null): RankItem[] =>
      ids.map((id, i) => {
        const j = other ? other.indexOf(id) : i;
        const delta = j - i;
        return {
          n: i + 1,
          id,
          name: subjectOf(id),
          active: active.has(id),
          move: !other ? "" : j < 0 ? "new" : delta > 0 ? `↑${delta}` : delta < 0 ? `↓${-delta}` : "=",
        };
      });

    cards.push({
      n,
      kind,
      hypothesisIds,
      entryIds: list<string>(base.entry_ids),
      reason: text(base.selection_reason),
      units: typeof base.units === "number" ? base.units : 0,
      cacheHit: base.cache_hit === true,
      banner,
      docs,
      comparison: field
        ? {
            field: humanize(text(field.field)),
            ledger: text(field.registry_value) || text(field.ledger_value),
            document: text(field.document_value),
            verdict: text(field.meaning) || (field.match ? "Match" : "Differs"),
            tone,
          }
        : null,
      points:
        typeof change?.evidence_points_before === "number" &&
        typeof change?.evidence_points_after === "number"
          ? { before: change.evidence_points_before, after: change.evidence_points_after }
          : null,
      state: change ? { from: text(change.from), to: text(change.to) } : null,
      before: rank(before, null),
      after: rank(after, before),
    });
  }
  return cards;
}

/** The latest change in evidence points the run log records for a hypothesis. */
export function pointsChange(
  runlog: RunEvent[],
  hypothesisId: string,
): { before: number; after: number; step: number } | null {
  for (let i = runlog.length - 1; i >= 0; i--) {
    const e = runlog[i];
    if (
      e.type === "state_change" &&
      e.hypothesis_id === hypothesisId &&
      typeof e.evidence_points_before === "number" &&
      typeof e.evidence_points_after === "number" &&
      typeof e.step === "number"
    ) {
      return { before: e.evidence_points_before, after: e.evidence_points_after, step: e.step };
    }
  }
  return null;
}

const REACHED_REVIEW = new Set<string>(["READY_FOR_REVIEW", "APPROVED_FOR_SUBMISSION", "ACCUSED"]);

/**
 * Where the scatter splits into zones. The contract sets no points threshold,
 * so the vertical line is the weakest hypothesis that actually reached review
 * (null if none has); the horizontal line is the median suspected exposure.
 */
export function scatterZones(hypotheses: Hypothesis[]): { points: number | null; exposure: number | null } {
  const reviewed = hypotheses.filter((h) => REACHED_REVIEW.has(h.state)).map((h) => h.evidence_points);
  const exposures = hypotheses.map((h) => h.severity.suspected_exposure).sort((a, b) => a - b);
  const mid = exposures.length >> 1;
  return {
    points: reviewed.length ? Math.min(...reviewed) : null,
    exposure: !exposures.length
      ? null
      : exposures.length % 2
        ? exposures[mid]
        : (exposures[mid - 1] + exposures[mid]) / 2,
  };
}

/**
 * Task 40: whether an accusation's practice result belongs to the finding's current payload. The
 * backend says so (`sent_payload_current`); an older snapshot without it is judged by the number of
 * cited entries, which differs when the payload changed after it was sent.
 */
export function resultIsCurrent(a: Accusation | undefined, f: Finding): boolean {
  if (!a?.practice_result) return false;
  if (a.sent_payload_current != null) return a.sent_payload_current;
  return a.practice_result.entries_cited === f.accusation.transaction_ids.length;
}
