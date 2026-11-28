import type { CaseSeverity, Hypothesis, Snapshot } from "./contract";

// How the case list groups hypotheses: by what the auditor has to do, findings first. Nothing here
// changes a state; it only arranges what the snapshot says.

export type CaseGroupId = "ready" | "approved" | "accused" | "strong" | "open" | "cleared" | "withdrawn";

export const CASE_GROUPS: { id: CaseGroupId; title: string; filter: string; hint: string }[] = [
  { id: "ready", title: "Needs your decision", filter: "Ready", hint: "verified and waiting for review" },
  { id: "approved", title: "Approved", filter: "Approved", hint: "in the tray or authorised, not sent" },
  { id: "accused", title: "Accused", filter: "Accused", hint: "sent" },
  { id: "strong", title: "Strong candidates", filter: "Strong candidate", hint: "never accused automatically" },
  { id: "open", title: "Still being investigated", filter: "Open", hint: "not proven" },
  { id: "cleared", title: "Cleared", filter: "Cleared", hint: "counter evidence speaks for them" },
  { id: "withdrawn", title: "Withdrawn", filter: "Withdrawn", hint: "recalled" },
];

export function caseGroup(snapshot: Snapshot, h: Hypothesis): CaseGroupId {
  switch (h.state) {
    case "READY_FOR_REVIEW": {
      // The server records a review at once but moves the hypothesis only at the next export.
      const findings = snapshot.findings.filter((f) => f.hypothesis_id === h.hypothesis_id);
      if (findings.some((f) => f.authorization || (f.review?.decision === "approved" && f.external_status === "not_accused"))) {
        return "approved";
      }
      if (findings.length > 0 && findings.every((f) => f.review?.decision === "rejected")) return "open";
      return "ready";
    }
    case "APPROVED_FOR_SUBMISSION":
      return "approved";
    case "ACCUSED":
      return "accused";
    case "CLEARED_FOR_HYPOTHESIS":
      return "cleared";
    case "WITHDRAWN":
      return "withdrawn";
  }
  // A strong candidate stays SUSPICION in the state machine; candidates[] says what it is.
  if ((snapshot.candidates ?? []).some((c) => c.hypothesis_id === h.hypothesis_id)) return "strong";
  return "open";
}

const BANDS = ["low", "medium", "high", "very_high"];

/** The most serious case severity on a hypothesis (task 25), from its findings and strong candidates. */
export function severityOf(snapshot: Snapshot, h: Hypothesis): CaseSeverity | null {
  const all = [
    ...snapshot.findings.filter((f) => f.hypothesis_id === h.hypothesis_id).map((f) => f.severity),
    ...(snapshot.candidates ?? []).filter((c) => c.hypothesis_id === h.hypothesis_id).map((c) => c.severity),
  ].filter((s): s is CaseSeverity => !!s);
  return all.sort(bySeverity)[0] ?? null;
}

const amountOf = (s: CaseSeverity) => s.documented_amount + (s.extent_amount ?? 0);
/** Higher band first, then the larger documented plus extent amount. */
export const bySeverity = (a: CaseSeverity, b: CaseSeverity) =>
  BANDS.indexOf(b.band) - BANDS.indexOf(a.band) || amountOf(b) - amountOf(a);

/** "Most serious first": hypotheses with a case severity by band and amount, then the rest by exposure. */
export function orderBySeriousness(snapshot: Snapshot, hypotheses: Hypothesis[]): Hypothesis[] {
  const sev = new Map(hypotheses.map((h) => [h.hypothesis_id, severityOf(snapshot, h)]));
  return [...hypotheses].sort((a, b) => {
    const sa = sev.get(a.hypothesis_id);
    const sb = sev.get(b.hypothesis_id);
    if (sa && sb) return bySeverity(sa, sb) || a.hypothesis_id.localeCompare(b.hypothesis_id);
    if (sa || sb) return sa ? -1 : 1;
    return byExposure(a, b);
  });
}

const byDisplayOrder = (a: Hypothesis, b: Hypothesis) =>
  a.display_order != null && b.display_order != null ? a.display_order - b.display_order : 0;

const byRank = (a: Hypothesis, b: Hypothesis) =>
  (a.rank ?? Number.MAX_SAFE_INTEGER) - (b.rank ?? Number.MAX_SAFE_INTEGER) || a.hypothesis_id.localeCompare(b.hypothesis_id);
const byExposure = (a: Hypothesis, b: Hypothesis) =>
  b.severity.suspected_exposure - a.severity.suspected_exposure || byRank(a, b);

/**
 * Hypotheses in the order the case list shows them: by group, then by the backend's
 * `display_order` when it sends one (task 25), else by exposure for decided groups (their ranking
 * score is 0 once nothing more is worth requesting) and by rank for open ones.
 */
export function orderCases(snapshot: Snapshot, hypotheses: Hypothesis[]): Hypothesis[] {
  const order = new Map(CASE_GROUPS.map((g, i) => [g.id, i]));
  const ranked = new Set<CaseGroupId>(["open", "strong"]);
  return hypotheses
    .map((h) => ({ h, g: caseGroup(snapshot, h) }))
    .sort(
      (a, b) =>
        order.get(a.g)! - order.get(b.g)! ||
        byDisplayOrder(a.h, b.h) ||
        (ranked.has(a.g) ? byRank(a.h, b.h) : byExposure(a.h, b.h)),
    )
    .map((x) => x.h);
}

const fold =(s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

/** Every word of the query appears in the case's subject, scheme, IDs or the names of its people. */
export function matchesSearch(snapshot: Snapshot, h: Hypothesis, query: string): boolean {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const label = (id: string) =>
    snapshot.nodes.find((n) => n.node_id === id || n.person_id === id || n.subject_id === id)?.label ?? "";
  const hay = fold(
    [
      h.hypothesis_id,
      h.scheme.replaceAll("_", " "),
      h.subject_id,
      label(h.subject_id),
      ...h.persons.flatMap((p) => [p.person_id, label(p.person_id)]),
      ...snapshot.findings
        .filter((f) => f.hypothesis_id === h.hypothesis_id)
        .flatMap((f) => [f.finding_id, f.accusation.name, f.accusation.employee_id]),
    ].join(" "),
  );
  return words.every((w) => hay.includes(w));
}
