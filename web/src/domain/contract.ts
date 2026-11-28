// Frontend contract v0.2. Field names are frozen by the contract; do not rename.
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
  hidden_links: { type: string; evidence_id?: string }[];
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
  persons: { person_id: string; roles: string[] }[];
  supporting_evidence: Evidence[];
  counter_evidence: Evidence[];
  gaps: string[];
  policy_refs: string[];
  /** Evidence ids of this hypothesis that cite a disclosure or delegation record. */
  disclosure_refs?: string[];
  delegation_refs?: string[];
}

export interface DocumentRecord {
  document_id: string | null;
  request_id?: string;
  entry_id: string;
  filename: string | null;
  content_type: string | null;
  status: "served" | "partial" | "unavailable" | "poor_quality" | string;
  parsed_by?: string;
  view_url?: string;
  reason?: string;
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
    floor: number;
    control_reserved: number;
    control_spent: number;
  };
  stage0: {
    ledger_lines?: number;
    entries: number;
    parse_rate_by_source: Record<string, number>;
    active_rules: string[];
    disabled_rules: { rule_id: string; missing: string[] }[];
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
