import type { Hypothesis, Snapshot } from "./contract";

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
    case "READY_FOR_REVIEW":
      return "ready";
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

const fold = (s: string) => s.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase();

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
