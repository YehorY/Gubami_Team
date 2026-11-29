// Frontend contract v0.3 (every 0.3 key is optional; a 0.2 snapshot is still valid). Field names are frozen by the contract; do not rename.
// The executable version is auditclue/contract.py; tests/golden holds files that pass it.

export type State =
  | "UNFLAGGED"
  | "SUSPICION"
  | "EVIDENCE_REQUESTED"
  | "CLEARED_FOR_HYPOTHESIS"
  | "READY_FOR_REVIEW"
  | "APPROVED_FOR_SUBMISSION"
  | "ACCUSED"
  | "WITHDRAWN";

export type Profile = "practice" | "final";
export type TwofaMode = "vonage" | "offline";

/** A reference to a source: a file row, a passage, a set of entries or a document field. */
export interface Ref {
  type: string;
  file?: string;
  row?: number | null;
  note?: string;
  page?: number | null;
  passage?: string;
  entry_ids?: string[];
  document_id?: string;
  field?: string;
  document_value?: string | null;
  registry_value?: string | null;
  /** 0.3: where a `row` or `passage` ref's records file can be opened (GET /records/{path}). */
  view_url?: string;
  /** 0.3: first cell of the referenced row, to check the right row is highlighted. `row` is the
   *  1-based data row after the header, not counting the preamble block at the top of the CSV. */
  row_key?: string;
  /** Proposed: the exact text as it stands in the file, when `document_value` is normalised or masked. */
  quote?: string;
  /** Proposed: 0-based line of the CSV header, when a preamble block sits above it. */
  header_line?: number;
}

export interface Policy {
  policy_id: string;
  value: number | string | null;
  source: string;
  ref: Ref | null;
}

export interface GraphNode {
  node_id: string;
  kind: "person" | "subject";
  label: string | null;
  person_id?: string;
  subject_id?: string;
  subject_kind?: string;
  employee_no?: string;
  title?: string | null;
  in_registry?: boolean;
  risk_points?: number;
  state: State;
}

export interface Edge {
  edge_id: string;
  person_id: string;
  subject_id: string;
  roles: { preparer: number; approver: number; beneficiary: number; interested_party: boolean };
  entry_count: number;
  total_amount: number;
  state: State;
  /** Labelled "links" on screen; the field name is frozen. */
  hidden_links: HiddenLink[];
}

/**
 * 0.3, tri-state `declared`: true = on the disclosures register (`declared_on` set, `declared_late`
 * set when the timing can be told); false = register checked, not on it (hidden); absent = not
 * checked (never shown as hidden).
 */
export interface HiddenLink {
  type: string;
  evidence_id?: string;
  declared?: boolean | null;
  declared_on?: string | null;
  declared_late?: boolean | null;
}

export interface EntryLine {
  line_id: string;
  account: string;
  debit: number | null;
  credit: number | null;
}

export interface Entry {
  entry_id: string;
  date: string;
  source?: string;
  subject_id?: string;
  invoice_no?: string | null;
  /** 0.3: the ledger's Memo column, verbatim. */
  memo?: string | null;
  amount: number;
  preparer_id?: string | null;
  approver_id?: string | null;
  rule_ids?: string[];
  requested?: boolean;
  request_id?: string | null;
  lines?: EntryLine[];
}

export interface Evidence {
  evidence_id: string;
  kind: "supporting" | "counter";
  source: "registry" | "history" | "document" | string;
  level: number;
  summary: string;
  ref: Ref | null;
}

export interface Hypothesis {
  hypothesis_id: string;
  subject_id: string;
  scheme: string;
  entry_ids: string[];
  state: State;
  topsis_score?: number | null;
  rank?: number | null;
  evidence_points: number;
  severity: {
    suspected_exposure: number;
    verified_loss: number | null;
    duration_days: number | null;
    flagged_entry_count: number;
  };
  persons: {
    person_id: string;
    roles: string[];
    /** 0.3: one plain sentence; never set for a person with a finding on this hypothesis. */
    not_responsible_reason?: string;
    not_responsible_evidence_ids?: string[];
  }[];
  supporting_evidence: Evidence[];
  counter_evidence: Evidence[];
  gaps: string[];
  policy_refs: string[];
  /** Evidence ids of this hypothesis that cite a disclosure or delegation record. */
  disclosure_refs?: string[];
  /** Task 25: 1…n, conclusions first (topsis_score is 0 on decided hypotheses). */
  display_order?: number;
  /** Task 25: one plain sentence per scheme value. */
  scheme_description?: string;
  delegation_refs?: string[];
  /**
   * Task 40: the findings whose accusation covers a ready case of this hypothesis. A person's ready
   * cases are merged into one finding, whose `hypothesis_id` is the primary case; every other case it
   * covers points to it here.
   */
  finding_ids?: string[];
}

/** Task 40: one sentence of the accusation's "Not to blame:" line, the staff it names and its sources. */
export interface NotToBlameRow {
  text: string;
  person_ids: string[];
  refs: Ref[];
}

export interface DocumentRecord {
  document_id: string | null;
  request_id?: string;
  entry_id: string;
  filename: string | null;
  content_type: string | null;
  status: "served" | "partial" | "unavailable" | "poor_quality" | string;
  /** "csv" | "html" | "pdf_text" | "gemini" | "none". */
  parsed_by?: string;
  sha256?: string;
  view_url?: string;
  reason?: string;
  /** Proposed: what the reader extracted from this document, field by field. */
  fields?: { field: string; value: string; page?: number | null }[];
}

export interface Finding {
  finding_id: string;
  hypothesis_id: string;
  person_id: string;
  responsibility_basis: string[];
  verification_status: "not_run" | "passed" | "failed";
  failed_checks: string[];
  suspected_exposure?: number;
  verified_loss?: number | null;
  policy_refs?: string[];
  accusation: {
    name: string;
    employee_id: string;
    transaction_ids: string[];
    document_ids: string[];
    reasoning: string;
  };
  review: { decision: "approved" | "rejected" | null; reason: string | null; at: string | null };
  external_status: "not_accused" | "accused" | "withdrawn";
  accusation_id: string | null;
  /** API overlay: the approval hash of the payload above. Echo it with every review. */
  fingerprint?: string;
  /** API overlay: authorised for accusation, the pipeline has not sent it yet. */
  authorization?: FindingAuthorization | null;
  /** Task 19a: a strong candidate an auditor promoted. The three keys come together or not at all. */
  promoted?: true | null;
  missing_elements?: string[] | null;
  promotion?: { promoted_by: string; reason: string; at: string; case_fingerprint: string } | null;
  /** Task 25: how serious this one case is. */
  severity?: CaseSeverity | null;
  /** Task 37: the person acted on a superior's written instruction; review who is responsible. */
  review_notes?: string[];
  /** Task 46: on a withdrawn finding, when the latest withdrawal happened. Only decisions after it count. */
  withdrawn_at?: string | null;
  /** Task 40: who the accusation text clears, sentence by sentence, with the sources it cites. */
  not_to_blame?: NotToBlameRow[];
  /** Task 56: an earlier send's outcome is unknown; no sender sends this person until GET /accuse settles it. */
  send_blocked?: FindingSendNote;
  /** Task 56: an authorisation exists but for an earlier text; it no longer counts (approve again). */
  authorization_stale?: FindingSendNote;
}

/** Task 56: why the sender does not send a finding now. */
export interface FindingSendNote {
  reason: string;
  since?: string;
}

/** Task 25 (`findings[].severity`, `candidates[].severity`), computed by the adapter; no LLM. */
export interface CaseSeverity {
  documented_amount: number;
  documented_entries: string[];
  extent_amount?: number;
  extent_entries?: string[];
  gain_to_person?: number;
  gain_basis?: string;
  exposure?: number;
  exposure_entry_count?: number;
  period_first?: string | null;
  period_last?: string | null;
  entry_count?: number;
  band: "low" | "medium" | "high" | "very_high" | string;
  band_basis?: string;
  scale_source?: string;
  median_entry?: number;
  approval_limit?: number;
  sentence: string;
}

export interface FindingAuthorization {
  status: "authorized";
  batch_id: string;
  at: string;
  twofa_mode: TwofaMode;
  twofa_verified: boolean;
}

/** Task 19a: a strong-candidate case and what an auditor promoting it must see and send. */
export interface Candidate {
  hypothesis_id: string;
  person_id: string;
  employee_no: string;
  status: "strong_candidate";
  case_fingerprint: string;
  missing_elements: string[];
  checks: string[];
  refusals: string[];
  promotable: boolean;
  promoted: boolean;
  /** Task 25. */
  severity?: CaseSeverity | null;
  /** Task 37: the second person of a pair, next to the primary's finding or strong candidate. */
  kind?: "accomplice";
  accomplice_of?: { person_id: string; hypothesis_id: string; relation: "peer" | "instructing_superior" | string };
  /** API overlay: the standing promotion; `current: false` means the evidence changed and it lapsed. */
  promotion?: {
    promoted_by: string;
    reason: string;
    at: string;
    case_fingerprint: string;
    current: boolean;
  } | null;
}

export interface PracticeResult {
  correct: boolean;
  found: number;
  culprits: number;
  wrong: number;
  entries_matched: number;
  entries_cited: number;
  message?: string;
}

export interface Accusation {
  accusation_id: string | null;
  finding_id: string;
  status: "not_sent" | "sent" | "failed" | "withdrawn";
  sent_at: string | null;
  twofa_mode: TwofaMode;
  practice_result: PracticeResult | null;
  /** API overlay: a withdrawal was requested for this sent accusation. */
  withdrawal_requested_at?: string | null;
  /** Task 40: on a sent or withdrawn accusation, whether the payload sent is the finding's current one. */
  sent_payload_current?: boolean;
}

export interface Snapshot {
  contract_version: string;
  run_id: string;
  generated_at?: string;
  profile: Profile;
  dataset: string;
  step: number;
  labels: {
    company: string;
    person_label?: string;
    subject_label?: string;
    currency: string;
    person_level: boolean;
  };
  budget: {
    unit: string;
    cap: number;
    spent: number;
    /** Optional since task 25: absent when the number of people to find is not known; never 0. */
    floor?: number | null;
    /** Optional since task 25: absent when no control sample is reserved. */
    control_reserved?: number | null;
    /** Task 25: the organisers' metered total, next to our own `spent`. */
    metered_units?: number | null;
    control_spent: number;
  };
  stage0: {
    ledger_lines?: number;
    entries: number;
    parse_rate_by_source: Record<string, number>;
    active_rules: string[];
    disabled_rules: { rule_id: string; missing: string[] }[];
    /** Task 25: the literal "chDB, embedded ClickHouse". */
    engine?: string;
    timings_seconds?: Record<string, number>;
  };
  policies: Policy[];
  nodes: GraphNode[];
  edges: Edge[];
  entries: Entry[];
  hypotheses: Hypothesis[];
  documents: DocumentRecord[];
  findings: Finding[];
  requests?: DocumentRequest[];
  accusations: Accusation[];
  /** Task 19a: strong candidates (absent in golden data and in every older snapshot). */
  candidates?: Candidate[] | null;
  /** Task 64 (optional): open alerts, humans first, then urgent > action > info, larger amounts first. */
  alerts?: Alert[] | null;
  /** Task 64 (optional): the operating agent's notes (`tell note`), oldest first. Speech, never an approval. */
  notes?: OperatorNote[] | null;
  /** Task 64 (optional): the next planned batch, as of the previous export. */
  plan?: PlanItem[] | null;
  /** Task 64 (optional): the opening report's verdict. */
  opening?: OpeningSummary | null;
}

/** Task 64: the case an alert is about. */
export interface AlertCase {
  finding_id?: string;
  hypothesis_id?: string;
  person_id?: string;
  person?: string;
  employee_no?: string;
  amount?: number;
  entries?: number;
  scale?: string;
  title?: string;
  scheme?: string;
}

/** Task 64: an alert: who must act (the agent or a human), what, and how it is resolved. */
export interface Alert {
  alert_id: string;
  level: "urgent" | "action" | "info";
  who: "agent" | "human";
  message: string;
  resolve: string;
  raised_at: string;
  case?: AlertCase | null;
  acked_at?: string | null;
}

export interface OperatorNote {
  note_id: string;
  at: string;
  by: "agent" | "operator";
  text: string;
}

export interface PlanItem {
  entry_id: string;
  tier: string;
  score: number;
  why: string;
}

export interface OpeningSummary {
  interpretation: string;
  worlds: {
    world: string;
    name: string;
    fired: number;
    available: number;
    of: number;
    signals: { signal_id: string; fired: boolean | null; text: string; why: string }[];
  }[];
  split: Record<string, number>;
}

/** One paid ask for the documents behind one to three entries. */
export interface DocumentRequest {
  request_id: string;
  api_request_id: string | null;
  step: number;
  entry_ids: string[];
  hypothesis_ids: string[];
  selection_reason: string;
  units: number;
  charged: boolean;
  cache_hit: boolean;
  is_control: boolean;
}

/** One line of run.jsonl. Fields beyond the common four depend on `type`. */
export interface RunEvent {
  seq: number;
  ts?: string;
  run_id?: string;
  type: string;
  step?: number;
  [field: string]: unknown;
}
