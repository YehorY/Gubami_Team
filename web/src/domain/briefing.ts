/**
 * Task 65: "Brief me" on a case. `GET /cases/{hypothesis_id}/briefing` and `POST /cases/{hypothesis_id}/ask`
 * (API_CONTRACT.md, Additions). A briefing changes nothing and is never sent to the organiser; its AI part is
 * labelled and is not evidence.
 */
import type { Snapshot } from "./contract";

export interface BriefSentence {
  text: string;
  cites: string[];
  why?: string;
}

export interface BriefElement {
  element: "contradiction" | "own_benefit" | "knowledge";
  label: string;
  found: boolean;
  summary: string | null;
  document_id: string | null;
  quote: string | null;
  more: number;
}

export interface BriefDocument {
  document_id: string;
  kind: string | null;
  entry_id: string | null;
  filename: string | null;
  view_url: string | null;
}

export interface DeterministicBrief {
  hypothesis_id: string;
  person_id: string | null;
  name: string | null;
  employee_no: string | null;
  role: string | null;
  scheme: string;
  status: string;
  alleged: string;
  scale: {
    amount: number | null;
    exposure: number | null;
    entries: number | null;
    period: [string | null, string | null];
    band: string | null;
    sentence: string | null;
    currency: string;
  };
  elements: BriefElement[];
  not_to_blame: { text: string; person_ids: string[]; document_ids: string[] }[];
  open_checks: string[];
  gaps: string[];
  gaps_total: number;
  missing: string[];
  review_notes: string[];
  state: Record<string, unknown>;
  asked: string;
  documents: BriefDocument[];
  fingerprint: string;
}

export interface AiBrief {
  label: string;
  explanation: BriefSentence[];
  checks: BriefSentence[];
  innocent_explanation: BriefSentence[];
  against_innocent: BriefSentence[];
  dropped: (BriefSentence & { part: string })[];
  cached?: boolean;
  model?: string | null;
}

export interface Briefing {
  hypothesis_id: string;
  person_id: string | null;
  fingerprint: string;
  deterministic: DeterministicBrief;
  ai: AiBrief | null;
  ai_label: string;
  ai_unavailable: string | null;
  never_sent: string;
}

export interface CaseAnswer {
  question: string;
  decision_refused: boolean;
  answer: BriefSentence[];
  for?: BriefSentence[];
  against?: BriefSentence[];
  note?: string;
  ai_unavailable?: string;
  ai_label: string;
}

export const AI_LABEL = "AI briefing - not evidence, not part of the accusation";
const DOC_ID = /doc-[0-9a-f]{20}/g;

/** A sentence's text split into plain parts and document citations; a cited id outside the case is not a link. */
export type CitePart = { kind: "text"; text: string } | { kind: "cite"; id: string; known: boolean };

export function citationParts(sentence: BriefSentence, caseIds: ReadonlySet<string>): CitePart[] {
  const parts: CitePart[] = [];
  const inline = new Set<string>();
  let last = 0;
  for (const m of sentence.text.matchAll(DOC_ID)) {
    if (m.index! > last) parts.push({ kind: "text", text: sentence.text.slice(last, m.index) });
    parts.push({ kind: "cite", id: m[0], known: caseIds.has(m[0]) });
    inline.add(m[0]);
    last = m.index! + m[0].length;
  }
  if (last < sentence.text.length) parts.push({ kind: "text", text: sentence.text.slice(last) });
  for (const id of sentence.cites) {
    if (!inline.has(id)) parts.push({ kind: "cite", id, known: caseIds.has(id) });
    inline.add(id);
  }
  return parts;
}

/** The sample briefing of the mock board: from the sample snapshot, with an invented AI part. */
export function mockBriefing(snapshot: Snapshot, hypothesisId: string): Briefing {
  const h = snapshot.hypotheses.find((x) => x.hypothesis_id === hypothesisId);
  if (!h) throw new Error(`No case ${hypothesisId}.`);
  const f = snapshot.findings.find((x) => x.hypothesis_id === hypothesisId);
  const person = f?.person_id ?? h.persons.find((p) => p.roles.length)?.person_id ?? null;
  const node = snapshot.nodes.find((n) => n.node_id === person);
  const docs = h.supporting_evidence.filter((e) => e.source === "document" && e.ref?.type === "field");
  const docOf = (e: (typeof docs)[number] | undefined): string | null =>
    e?.ref?.type === "field" ? (e.ref.document_id ?? null) : null;
  const quoteOf = (e: (typeof docs)[number] | undefined): string | null =>
    e?.ref?.type === "field" ? (e.ref.quote ?? e.ref.document_value ?? null) : null;
  const docIds = [...new Set(docs.map(docOf).filter((d): d is string => !!d))];
  const first = docIds[0] ?? null;
  const elements: BriefElement[] = (["contradiction", "own_benefit", "knowledge"] as const).map((element, i) => {
    const e = docs[i];
    return {
      element,
      label: ["Contradiction", "Own benefit", "Knowledge"][i],
      found: !!e,
      summary: e?.summary ?? null,
      document_id: docOf(e),
      quote: quoteOf(e),
      more: 0,
    };
  });
  const cite = first ? [first] : [];
  return {
    hypothesis_id: hypothesisId,
    person_id: person,
    fingerprint: "mock",
    deterministic: {
      hypothesis_id: hypothesisId,
      person_id: person,
      name: node?.label ?? null,
      employee_no: node?.kind === "person" ? (node.employee_no ?? null) : null,
      role: node?.kind === "person" ? (node.title ?? null) : null,
      scheme: h.scheme,
      status: f ? (f.external_status === "accused" ? "accused" : f.verification_status === "passed" ? "ready" : "held") : "open",
      alleged: f ? f.accusation.reasoning.split("\n")[0] : `${node?.label ?? "No one yet"}: an open ${h.scheme.replace(/_/g, " ")} case.`,
      scale: {
        amount: h.severity.suspected_exposure,
        exposure: h.severity.suspected_exposure,
        entries: h.severity.flagged_entry_count,
        period: [null, null],
        band: null,
        sentence: f?.severity?.sentence ?? null,
        currency: snapshot.labels.currency,
      },
      elements,
      not_to_blame: (f?.not_to_blame ?? []).map((n) => ({ text: n.text, person_ids: n.person_ids, document_ids: [] })),
      open_checks: h.counter_evidence.map((e) => e.summary),
      gaps: h.gaps.slice(0, 12),
      gaps_total: h.gaps.length,
      missing: f?.missing_elements ?? [],
      review_notes: f?.review_notes ?? [],
      state: { status: f?.external_status ?? null },
      asked: "Read the alleged sentence and the three elements with their documents; then Approve or Reject.",
      documents: docIds.map((id) => ({ document_id: id, kind: null, entry_id: null, filename: null, view_url: null })),
      fingerprint: "mock",
    },
    ai: first
      ? {
          label: AI_LABEL,
          explanation: [{ text: "Sample text: the documents of this case are summarised here, each sentence with its source.", cites: cite }],
          checks: [{ text: "Sample check: open the cited document and compare it with the entry.", cites: cite }],
          innocent_explanation: [{ text: "Sample: a keying error.", cites: cite }],
          against_innocent: [{ text: "Sample: the document shows the same value twice.", cites: cite }],
          dropped: [],
          cached: false,
          model: "mock",
        }
      : null,
    ai_label: AI_LABEL,
    ai_unavailable: first ? null : "no document in this sample case",
    never_sent: "This briefing changes nothing and is never sent to the organiser.",
  };
}
