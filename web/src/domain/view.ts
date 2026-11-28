import type { Edge, GraphNode, Ref, RunEvent, Snapshot, State } from "./contract";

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
  APPROVED_FOR_SUBMISSION: { label: "Approved for submission", glyph: "▲", bg: "var(--orange)", fg: "#fff", borderStyle: "solid", border: "var(--orange)", strike: false },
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
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency,
    minimumFractionDigits: cents ? 2 : 0,
    maximumFractionDigits: cents ? 2 : 0,
  }).format(amount);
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
  kind: "request" | "control" | "rejected" | "limited";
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

/** One card per paid or rejected request, built from the run log (contract §3). */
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
    if (!request && !rejected) continue;
    const base = request ?? rejected!;
    const limited = find("rate_limited");
    const unreadable = find("extraction_failed");

    const kind: StepCard["kind"] = !request
      ? "rejected"
      : request.is_control
        ? "control"
        : limited
          ? "limited"
          : "request";
    const banner = !request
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
    const hypothesisIds = list<string>(base.hypothesis_ids);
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
