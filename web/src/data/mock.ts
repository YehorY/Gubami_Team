import type { Evidence, HiddenLink, Hypothesis, RunEvent, Snapshot, State } from "@/domain/contract";

// Invented data in the shape of contract v0.2, for building and demoing the UI
// without a backend. None of these names occur in the practice data.

const ev = (
  id: string,
  kind: Evidence["kind"],
  source: string,
  level: number,
  summary: string,
  ref: Evidence["ref"],
): Evidence => ({ evidence_id: id, kind, source, level, summary, ref });

const ledger = (entry_ids: string[]) => ({ type: "entries", entry_ids });

// The backend's formula (auditclue/cases.py): 1/3/9/27 points per supporting item by
// level, with level 1 capped at 2 points and level 2 at 6. Counter evidence adds nothing.
const LEVEL_POINTS: Record<number, number> = { 1: 1, 2: 3, 3: 9, 4: 27 };
const LEVEL_CAPS: Record<number, number> = { 1: 2, 2: 6 };

export function evidencePoints(evidence: Evidence[]): number {
  const totals: Record<number, number> = {};
  for (const e of evidence) {
    if (e.kind === "supporting") totals[e.level] = (totals[e.level] ?? 0) + (LEVEL_POINTS[e.level] ?? 0);
  }
  return Object.entries(totals).reduce(
    (sum, [level, points]) => sum + Math.min(points, LEVEL_CAPS[Number(level)] ?? points),
    0,
  );
}

function hypothesis(
  id: string,
  subject_id: string,
  scheme: string,
  state: State,
  rank: number | null,
  severity: [number, number | null, number, number],
  persons: [id: string, roles: string[], notResponsibleReason?: string, evidenceIds?: string[]][],
  evidence: Evidence[],
  gaps: string[] = [],
  entry_ids: string[] = [],
  policy_refs: string[] = [],
): Hypothesis {
  return {
    hypothesis_id: id,
    subject_id,
    scheme,
    entry_ids,
    state,
    rank,
    topsis_score: rank ? Math.round((0.9 - rank * 0.09) * 100) / 100 : null,
    evidence_points: evidencePoints(evidence),
    severity: {
      suspected_exposure: severity[0],
      verified_loss: severity[1],
      duration_days: severity[2],
      flagged_entry_count: severity[3],
    },
    persons: persons.map(([person_id, roles, reason, ids]) => ({
      person_id,
      roles,
      ...(reason ? { not_responsible_reason: reason, not_responsible_evidence_ids: ids ?? [] } : {}),
    })),
    supporting_evidence: evidence.filter((e) => e.kind === "supporting"),
    counter_evidence: evidence.filter((e) => e.kind === "counter"),
    gaps,
    policy_refs,
  };
}

const DANA = "p-99901";
const ROBIN = "p-99412";
const LEE = "p-99230";
const MORGAN = "p-99655";
const CASEY = "p-99108";
// Task 61: one finding per send state the board must say plainly.
const JORDAN = "p-99377"; // authorised, but an earlier send's outcome is unknown (send_blocked)
const AVERY = "p-99520"; // authorised for an earlier text (authorization_stale)
const SAM = "p-99733"; // sent, then withdrawn

const MOCKVALE = "S:Mockvale Supply Co";
const BRIGHTWELL = "S:Brightwell Staffing LLC";
const GHOST = "E:p-99917";
const NORTHGATE = "S:Northgate Realty";
const UNKNOWN = "C-0931";
const HARLAN = "S:Harlan Tooling";
const KESSLER = "S:Kessler Freight";
const QUARRY = "S:Quarry Lane Metals";
const FENWICK = "S:Fenwick Parts";
const ALDER = "S:Alder Signworks";

const H021_ENTRIES = ["GJ-2025-0021840", "GJ-2025-0021877", "GJ-2025-0021902"];

const person = (id: string, label: string, title: string, state: State) =>
  ({ node_id: id, kind: "person" as const, label, person_id: id, title, state });
const subject = (id: string, label: string | null, subject_kind: string, state: State, in_registry = true) =>
  ({ node_id: id, kind: "subject" as const, label, subject_id: id, subject_kind, in_registry, state });
const edge = (
  person_id: string,
  subject_id: string,
  roles: [number, number, boolean],
  total_amount: number,
  state: State,
  hidden_links: HiddenLink[] = [],
) => ({
  edge_id: `${person_id}|${subject_id}`,
  person_id,
  subject_id,
  roles: { preparer: roles[0], approver: roles[1], beneficiary: 0, interested_party: roles[2] },
  entry_count: Math.max(roles[0], roles[1]),
  total_amount,
  state,
  hidden_links,
});

const lines = (amount: number) => [
  { line_id: "Dr", account: "6120 Purchased services", debit: amount, credit: null },
  { line_id: "Cr", account: "1010 Cash, operating account", debit: null, credit: amount },
];

export function createMockSnapshot(): Snapshot {
  return {
    contract_version: "0.2",
    run_id: "mock-run",
    profile: "practice",
    dataset: "mock data",
    step: 7,
    labels: { company: "Mockridge Fabrication, Inc.", currency: "USD", person_level: true },
    budget: { unit: "entries", cap: 300, spent: 12, floor: 6, control_reserved: 30, control_spent: 1 },
    stage0: {
      ledger_lines: 107930,
      entries: 45165,
      parse_rate_by_source: { "Accounts Payable": 0.998, "Cash Disbursements": 1, Payroll: 0.982, "Expense Claims": 1 },
      active_rules: ["phantom_supplier", "fast_payment", "split_purchases", "duplicate_payments", "ghost_payroll"],
      disabled_rules: [{ rule_id: "price_drift", missing: ["unit_price"] }],
    },
    policies: [
      {
        policy_id: "payment_terms_days",
        value: 30,
        source: "registry",
        ref: { type: "passage", file: "company/policy-pay.pdf", page: 4, passage: "Supplier invoices are payable net 30 days from the invoice date." },
      },
      { policy_id: "approval_limit:purchasing_manager", value: null, source: "unknown", ref: null },
    ],
    nodes: [
      person(DANA, "Dana Q. Mockford", "Purchasing manager", "READY_FOR_REVIEW"),
      person(ROBIN, "Robin X. Sampleton", "Accounts payable specialist", "UNFLAGGED"),
      person(LEE, "Lee T. Fakenham", "Operations director", "EVIDENCE_REQUESTED"),
      person(MORGAN, "Morgan A. Testwell", "Payroll lead", "SUSPICION"),
      person(CASEY, "Casey R. Placeholder", "Plant manager", "ACCUSED"),
      person(JORDAN, "Jordan P. Mockley", "Maintenance supervisor", "APPROVED_FOR_SUBMISSION"),
      person(AVERY, "Avery M. Dummond", "Facilities coordinator", "READY_FOR_REVIEW"),
      person(SAM, "Sam E. Fictor", "Marketing lead", "WITHDRAWN"),
      subject(MOCKVALE, "Mockvale Supply Co", "supplier", "READY_FOR_REVIEW", false),
      subject(BRIGHTWELL, "Brightwell Staffing LLC", "supplier", "EVIDENCE_REQUESTED"),
      subject(GHOST, "Employee p-99917", "employee", "SUSPICION"),
      subject(NORTHGATE, "Northgate Realty", "landlord", "SUSPICION"),
      subject(UNKNOWN, null, "unknown", "SUSPICION", false),
      subject(HARLAN, "Harlan Tooling", "supplier", "ACCUSED"),
      subject(KESSLER, "Kessler Freight", "supplier", "CLEARED_FOR_HYPOTHESIS"),
      subject(QUARRY, "Quarry Lane Metals", "supplier", "APPROVED_FOR_SUBMISSION"),
      subject(FENWICK, "Fenwick Parts", "supplier", "READY_FOR_REVIEW"),
      subject(ALDER, "Alder Signworks", "supplier", "WITHDRAWN"),
    ],
    edges: [
      edge(DANA, MOCKVALE, [0, 11, true], 107800, "READY_FOR_REVIEW", [{ type: "supplier_bank_matches_employee", evidence_id: "EV-014", declared: false }]),
      edge(ROBIN, MOCKVALE, [11, 0, false], 107800, "UNFLAGGED"),
      edge(ROBIN, BRIGHTWELL, [3, 0, false], 18750, "UNFLAGGED"),
      edge(LEE, BRIGHTWELL, [0, 3, false], 18750, "EVIDENCE_REQUESTED"),
      edge(LEE, KESSLER, [0, 4, true], 12600, "CLEARED_FOR_HYPOTHESIS", [{ type: "relative_works_at_supplier", declared: true, declared_on: "2024-03-11", declared_late: false }]),
      edge(CASEY, HARLAN, [0, 6, false], 61200, "ACCUSED"),
      edge(ROBIN, HARLAN, [6, 0, false], 61200, "UNFLAGGED"),
      // A link the disclosures register was not checked for: "not checked", never "hidden".
      edge(MORGAN, GHOST, [14, 14, false], 84000, "SUSPICION", [{ type: "shares_pay_account", evidence_id: "EV-032" }]),
      edge(ROBIN, NORTHGATE, [6, 0, false], 7900, "UNFLAGGED"),
      edge(JORDAN, QUARRY, [0, 4, false], 23600, "APPROVED_FOR_SUBMISSION"),
      edge(AVERY, FENWICK, [0, 3, true], 14250, "READY_FOR_REVIEW"),
      edge(SAM, ALDER, [0, 2, false], 8800, "WITHDRAWN"),
    ],
    entries: [
      ["GJ-2025-0021840", "2025-03-04", "INV-1182", false],
      ["GJ-2025-0021877", "2025-03-28", "INV-1207", true],
      ["GJ-2025-0021902", "2025-04-14", "INV-1231", true],
    ].map(([entry_id, date, invoice_no, requested]) => ({
      entry_id: entry_id as string,
      date: date as string,
      source: "Accounts Payable",
      subject_id: MOCKVALE,
      invoice_no: invoice_no as string,
      memo: `AP pymt - Mockvale Supply Co inv ${invoice_no as string}`,
      amount: 9800,
      preparer_id: ROBIN,
      approver_id: DANA,
      rule_ids: ["phantom_supplier", "fast_payment"],
      requested: requested as boolean,
      request_id: requested ? "R-007" : null,
      lines: lines(9800),
    })),
    hypotheses: [
      hypothesis(
        "H-021", MOCKVALE, "phantom_supplier", "READY_FOR_REVIEW", 1, [29400, 29400, 41, 3],
        [[DANA, ["approver", "interested_party"]], [ROBIN, ["preparer"], "Keyed the invoices as part of the job: accounts payable enters what purchasing approves. No link to the supplier found."]],
        [
          ev("EV-002", "supporting", "registry", 3, "Supplier paid 11 times in 2025 but absent from the supplier list", { type: "row", file: "company/supplier-list.csv", row: null, note: "no matching row", view_url: "/records/company/supplier-list.csv" }),
          ev("EV-005", "supporting", "history", 2, "Paid 3 days after invoice against 30-day terms", ledger(H021_ENTRIES)),
          ev("EV-014", "supporting", "document", 4, "Supplier bank account equals the payroll account of p-99901", { type: "field", document_id: "DOC-88213", page: 1, field: "bank_account", document_value: "•••• 4471", registry_value: "•••• 4471", quote: "0098 2231 4471" }),
          ev("EV-016", "counter", "history", 1, "A goods receipt was posted for 1 of the 3 entries", ledger(["GJ-2025-0021840"])),
        ],
        ["GJ-2025-0021902: invoice unavailable"],
        H021_ENTRIES,
        ["payment_terms_days", "approval_limit:purchasing_manager"],
      ),
      hypothesis(
        "H-017", BRIGHTWELL, "duplicate_payments", "EVIDENCE_REQUESTED", 2, [18750, null, 12, 3],
        [[LEE, ["approver"]], [ROBIN, ["preparer"]]],
        [
          ev("EV-021", "supporting", "history", 2, "Invoice number INV-7730 paid twice, 9 days apart", ledger(["GJ-2025-0015530", "GJ-2025-0015531"])),
          ev("EV-022", "supporting", "document", 4, "DOC-87655 shows INV-7730 issued once; the second copy is unreadable", { type: "field", document_id: "DOC-87655", page: 1, field: "invoice_no", document_value: "INV-7730" }),
        ],
        ["GJ-2025-0015544: document unreadable (poor quality)"],
      ),
      hypothesis(
        "H-008", GHOST, "ghost_payroll", "SUSPICION", 3, [84000, null, 210, 14],
        [[MORGAN, ["preparer", "approver"]]],
        [
          ev("EV-031", "supporting", "registry", 3, "p-99917 has no badge, benefits or tax record", { type: "row", file: "company/employee-registry.csv", row: 4, row_key: "p-99917", field: "badge_issued", view_url: "/records/company/employee-registry.csv" }),
          ev("EV-032", "supporting", "history", 2, "Salary paid for 7 months to an account shared with p-99655", ledger(Array.from({ length: 14 }, (_, i) => `GJ-2025-00033${10 + i}`))),
        ],
        ["Request rejected by the organisers: payroll entries are outside the document pool"],
      ),
      hypothesis(
        "H-012", NORTHGATE, "price_drift", "SUSPICION", 4, [7900, null, 180, 6],
        [[ROBIN, ["preparer"]]],
        [
          ev("EV-041", "supporting", "history", 2, "Rent rose 4 times in 6 months without a recorded amendment", ledger(["GJ-2025-0018207"])),
          ev("EV-042", "counter", "document", 2, "Lease page 1 names an index clause; the page with the rate is missing", { type: "passage", file: "DOC-88102", page: 1, passage: "Indexation" }),
        ],
        ["GJ-2025-0018207: lease page 2 of 3 missing", "Approver field is empty on all 6 entries"],
      ),
      hypothesis(
        "H-026", UNKNOWN, "round_trip_transfers", "SUSPICION", 5, [3300, null, 9, 2],
        [],
        [ev("EV-051", "supporting", "history", 1, "Two transfers out and back within 9 days, same amount", ledger(["GJ-2025-0040110", "GJ-2025-0040188"]))],
        ["Subject kind unknown: no match in the supplier, customer or employee lists"],
      ),
      hypothesis(
        "H-030", HARLAN, "split_purchases", "ACCUSED", null, [61200, 61200, 96, 6],
        [[CASEY, ["approver"]], [ROBIN, ["preparer"]]],
        [
          ev("EV-061", "supporting", "history", 2, "3 purchase orders one day apart, each under the $25,000 limit", ledger(["GJ-2025-0007711", "GJ-2025-0007719", "GJ-2025-0007732"])),
          ev("EV-062", "supporting", "document", 4, "One quotation for $61,200.00 covers all 3 purchase orders", { type: "field", document_id: "DOC-87001", page: 1, field: "total", document_value: "$61,200.00", registry_value: "3 × $20,400.00" }),
        ],
      ),
      hypothesis(
        "H-019", KESSLER, "fast_payment", "CLEARED_FOR_HYPOTHESIS", null, [12600, 0, 30, 4],
        [[LEE, ["approver"]]],
        [
          ev("EV-071", "supporting", "history", 2, "Paid in 2 days against 30-day terms", ledger(["GJ-2025-0011203", "GJ-2025-0011240"])),
          ev("EV-072", "counter", "document", 4, "Signed early-payment discount contract covers all 4 entries", { type: "passage", file: "DOC-87210", page: 2, passage: "2% 2 days" }),
        ],
      ),
      hypothesis(
        "H-033", QUARRY, "duplicate_payments", "APPROVED_FOR_SUBMISSION", null, [23600, 11800, 21, 4],
        [[JORDAN, ["approver"]]],
        [
          ev("EV-081", "supporting", "history", 2, "Invoice QL-5521 paid twice, 21 days apart", ledger(["GJ-2025-0026610", "GJ-2025-0026688"])),
          ev("EV-082", "supporting", "document", 4, "DOC-88440 shows QL-5521 issued once for $11,800.00", { type: "field", document_id: "DOC-88440", page: 1, field: "invoice_no", document_value: "QL-5521" }),
        ],
        [],
        ["GJ-2025-0026610", "GJ-2025-0026688"],
      ),
      hypothesis(
        "H-035", FENWICK, "phantom_supplier", "READY_FOR_REVIEW", null, [14250, 14250, 60, 3],
        [[AVERY, ["approver", "interested_party"]]],
        [
          ev("EV-091", "supporting", "registry", 3, "Supplier paid 3 times but absent from the supplier list", { type: "row", file: "company/supplier-list.csv", row: null, note: "no matching row", view_url: "/records/company/supplier-list.csv" }),
          ev("EV-092", "supporting", "document", 4, "Supplier address on DOC-88502 is the home address of p-99520", { type: "field", document_id: "DOC-88502", page: 1, field: "address", document_value: "14 Elm Row" }),
        ],
        [],
        ["GJ-2025-0031101", "GJ-2025-0031140", "GJ-2025-0031177"],
      ),
      hypothesis(
        "H-037", ALDER, "split_purchases", "WITHDRAWN", null, [8800, null, 2, 2],
        [[SAM, ["approver"]]],
        [ev("EV-095", "supporting", "history", 2, "Two orders one day apart, each just under the $5,000 limit", ledger(["GJ-2025-0012201", "GJ-2025-0012230"]))],
        [],
        ["GJ-2025-0012201", "GJ-2025-0012230"],
      ),
    ],
    documents: [
      { document_id: "DOC-88213", request_id: "R-007", entry_id: "GJ-2025-0021877", filename: "invoice-INV-1207.html", content_type: "text/html", status: "served", parsed_by: "html", view_url: "/documents/DOC-88213",
        fields: [
          { field: "supplier", value: "Mockvale Supply Co", page: 1 },
          { field: "invoice_no", value: "INV-1207", page: 1 },
          { field: "invoice_date", value: "2025-03-25", page: 1 },
          { field: "amount", value: "9800.00", page: 1 },
          { field: "terms", value: "Net 30", page: 1 },
          { field: "bank_account", value: "0098 2231 4471", page: 1 },
        ] },
      { document_id: null, request_id: "R-007", entry_id: "GJ-2025-0021902", filename: null, content_type: null, status: "unavailable", parsed_by: "none", reason: "Invoice not on file" },
      { document_id: "DOC-87657", request_id: "R-004", entry_id: "GJ-2025-0015544", filename: "invoice-INV-7730-copy.jpg", content_type: "image/jpeg", status: "poor_quality", parsed_by: "none" },
      { document_id: "DOC-88102", request_id: "R-006", entry_id: "GJ-2025-0018207", filename: "lease-northgate.pdf", content_type: "application/pdf", status: "partial", parsed_by: "gemini" },
    ],
    findings: [
      {
        finding_id: "F-004",
        hypothesis_id: "H-021",
        person_id: DANA,
        responsibility_basis: ["interested_party", "approver"],
        verification_status: "passed",
        failed_checks: [],
        suspected_exposure: 29400,
        verified_loss: 29400,
        accusation: {
          name: "Dana Q. Mockford",
          employee_id: DANA,
          transaction_ids: H021_ENTRIES,
          document_ids: ["DOC-88213"],
          reasoning:
            "Dana Q. Mockford (p-99901), purchasing manager, approved 3 payments totalling $29,400.00 to Mockvale Supply Co, a supplier absent from the supplier list. The bank account on invoice INV-1207 (DOC-88213, page 1) equals her own payroll account.",
        },
        review: { decision: null, reason: null, at: null },
        external_status: "not_accused",
        accusation_id: null,
        severity: {
          documented_amount: 29400,
          documented_entries: H021_ENTRIES,
          extent_amount: 0,
          extent_entries: [],
          gain_to_person: 29400,
          gain_basis: "payments into an account the documents tie to the person",
          period_first: "2025-03-04",
          period_last: "2025-04-14",
          entry_count: 3,
          band: "high",
          band_basis: "29,400.00 is 12.3 times the company's median Accounts Payable entry (2,390.00)",
          scale_source: "Accounts Payable",
          median_entry: 2390,
          sentence: "Documented 29,400.00 over 3 entries (Mar–Apr 2025); the documents show 29,400.00 gained by the person.",
        },
      },
      {
        finding_id: "F-006",
        hypothesis_id: "H-017",
        person_id: LEE,
        responsibility_basis: ["approver"],
        verification_status: "failed",
        failed_checks: [
          "Field comparison reproduced on both entries: second document unreadable",
          "Every cited entry has a requested document",
        ],
        accusation: {
          name: "Lee T. Fakenham",
          employee_id: LEE,
          transaction_ids: ["GJ-2025-0015530", "GJ-2025-0015531"],
          document_ids: ["DOC-87655"],
          reasoning: "Lee T. Fakenham (p-99230) approved two payments against invoice INV-7730.",
        },
        review: { decision: null, reason: null, at: null },
        external_status: "not_accused",
        accusation_id: null,
      },
      {
        finding_id: "F-001",
        hypothesis_id: "H-030",
        person_id: CASEY,
        responsibility_basis: ["approver"],
        verification_status: "passed",
        failed_checks: [],
        accusation: {
          name: "Casey R. Placeholder",
          employee_id: CASEY,
          transaction_ids: ["GJ-2025-0007711", "GJ-2025-0007719", "GJ-2025-0007732"],
          document_ids: ["DOC-87001"],
          reasoning:
            "Casey R. Placeholder (p-99108), plant manager, approved 3 purchase orders one day apart that one quotation (DOC-87001) shows to be a single $61,200.00 purchase, split under the $25,000 limit.",
        },
        review: { decision: "approved", reason: null, at: "2026-11-28T12:40:00Z" },
        external_status: "accused",
        accusation_id: "acc_0001",
      },
      // Task 61: authorised, and the loop's POST got no answer: nobody sends it until GET /accuse settles it.
      {
        finding_id: "F-009",
        hypothesis_id: "H-033",
        person_id: JORDAN,
        responsibility_basis: ["approver"],
        verification_status: "passed",
        failed_checks: [],
        accusation: {
          name: "Jordan P. Mockley",
          employee_id: JORDAN,
          transaction_ids: ["GJ-2025-0026610", "GJ-2025-0026688"],
          document_ids: ["DOC-88440"],
          reasoning:
            "Jordan P. Mockley (p-99377), maintenance supervisor, approved two payments of invoice QL-5521 to Quarry Lane Metals 21 days apart; DOC-88440 shows the invoice was issued once.",
        },
        review: { decision: "approved", reason: null, at: "2026-11-29T01:58:00Z" },
        external_status: "not_accused",
        accusation_id: null,
        authorization: { status: "authorized", batch_id: "batch_mock09", at: "2026-11-29T02:00:00Z", twofa_mode: "vonage", twofa_verified: false },
        send_blocked: {
          reason:
            "an earlier send's outcome is unknown (no answer, an error, or the sender stopped during it): not sent again until GET /accuse settles it or the operator marks it not sent",
          since: "2026-11-29T02:00:04Z",
        },
      },
      // Task 61: authorised, then a batch rebuilt the case: that authorisation is for an earlier text.
      {
        finding_id: "F-011",
        hypothesis_id: "H-035",
        person_id: AVERY,
        responsibility_basis: ["interested_party", "approver"],
        verification_status: "passed",
        failed_checks: [],
        accusation: {
          name: "Avery M. Dummond",
          employee_id: AVERY,
          transaction_ids: ["GJ-2025-0031101", "GJ-2025-0031140", "GJ-2025-0031177"],
          document_ids: ["DOC-88502"],
          reasoning:
            "Avery M. Dummond (p-99520), facilities coordinator, approved 3 payments totalling $14,250.00 to Fenwick Parts, a supplier absent from the supplier list whose address on DOC-88502 is her own home address.",
        },
        review: { decision: null, reason: null, at: null },
        external_status: "not_accused",
        accusation_id: null,
        authorization_stale: {
          reason:
            "authorised for an earlier text; the text changed since, so that authorisation no longer counts: review and authorise the current text",
          since: "2026-11-29T01:40:00Z",
        },
      },
      // Task 61 (L6): sent, then withdrawn: counted as withdrawn, never as sent.
      {
        finding_id: "F-012",
        hypothesis_id: "H-037",
        person_id: SAM,
        responsibility_basis: ["approver"],
        verification_status: "passed",
        failed_checks: [],
        accusation: {
          name: "Sam E. Fictor",
          employee_id: SAM,
          transaction_ids: ["GJ-2025-0012201", "GJ-2025-0012230"],
          document_ids: ["DOC-87120"],
          reasoning:
            "Sam E. Fictor (p-99733), marketing lead, approved two orders to Alder Signworks one day apart, each just under the $5,000 approval limit.",
        },
        review: { decision: null, reason: null, at: null },
        external_status: "withdrawn",
        accusation_id: "acc_0002",
        withdrawn_at: "2026-11-28T18:20:00Z",
      },
    ],
    // Task 19a: a strong candidate the gate will not accuse by itself; an auditor may promote it.
    candidates: [
      {
        hypothesis_id: "H-008",
        person_id: MORGAN,
        employee_no: "10655",
        status: "strong_candidate",
        case_fingerprint: "5d0c1f6be2a94c3e8f7a1b2c3d4e5f60718293a4b5c6d7e8f90112233445566a",
        missing_elements: ["that Morgan A. Testwell knew the entries were wrong"],
        checks: [
          "open check: confirm p-99917 is not a seasonal worker paid through an agency",
          "document needed: payslip for GJ-2025-0003318",
        ],
        refusals: [],
        promotable: true,
        promoted: false,
      },
    ],
    accusations: [
      { accusation_id: null, finding_id: "F-004", status: "not_sent", sent_at: null, twofa_mode: "vonage", practice_result: null },
      {
        accusation_id: "acc_0001",
        finding_id: "F-001",
        status: "sent",
        sent_at: "2026-11-28T12:41:00Z",
        twofa_mode: "vonage",
        practice_result: { correct: true, found: 1, culprits: 6, wrong: 0, entries_matched: 3, entries_cited: 3 },
      },
      { accusation_id: null, finding_id: "F-009", status: "not_sent", sent_at: null, twofa_mode: "vonage", practice_result: null },
      { accusation_id: null, finding_id: "F-011", status: "not_sent", sent_at: null, twofa_mode: "vonage", practice_result: null },
      {
        accusation_id: "acc_0002",
        finding_id: "F-012",
        status: "withdrawn",
        sent_at: "2026-11-28T18:02:00Z",
        twofa_mode: "vonage",
        practice_result: null,
        sent_payload_current: true,
      },
    ],
    // Task 64: what the operating agent did and what it asks of the humans.
    alerts: [
      {
        alert_id: "A-1a2b3c4d5e",
        level: "urgent",
        who: "human",
        message: "the send to Lee R. Mockford has an unknown outcome: timeout",
        resolve: "the loop asks GET /accuse every 30 s; check by hand before marking it not sent",
        raised_at: "2026-11-29T10:40:00Z",
        case: { hypothesis_id: "H-017", person_id: LEE, person: "Lee R. Mockford", amount: 4200, entries: 2, scale: "Documented 4,200.00 over 2 entries (Mar 2025)" },
      },
      {
        alert_id: "A-2b3c4d5e6f",
        level: "action",
        who: "human",
        message: "Dana K. Mockett is ready: review it",
        resolve: "board: open the finding, read it, Approve... then authorise with the SMS code",
        raised_at: "2026-11-29T10:31:00Z",
        case: { finding_id: "F-004", hypothesis_id: "H-021", person_id: DANA, person: "Dana K. Mockett", amount: 48250.5, entries: 3, scale: "Documented 48,250.50 over 3 entries (Feb–Apr 2025); the documents show 48,250.50 gained by the person." },
      },
      {
        alert_id: "A-3c4d5e6f70",
        level: "action",
        who: "human",
        message: "Morgan A. Testwell is a strong candidate: decide on promotion (missing: knowledge)",
        resolve: "board: Candidates, read it; two people agree before Promote to a finding (rule 6)",
        raised_at: "2026-11-29T10:35:00Z",
        case: { hypothesis_id: "H-008", person_id: MORGAN, person: "Morgan A. Testwell", amount: 9600, entries: 4, scale: "Documented 9,600.00 over 4 entries (Jan–Apr 2025)" },
      },
      {
        alert_id: "A-4d5e6f7081",
        level: "action",
        who: "agent",
        message: "paused: T2:duplicate_payment after 5 dry units",
        resolve: "only with a reason: tell final unpause T2:duplicate_payment",
        raised_at: "2026-11-29T10:20:00Z",
      },
    ],
    notes: [
      { note_id: "n-1", at: "2026-11-29T09:21:00Z", by: "agent", text: "Aaron said at 09:20: cap 120, sweep 0, batch 10. Starting the loop." },
      { note_id: "n-2", at: "2026-11-29T10:05:00Z", by: "agent", text: "Batch 4 bought 10 entries (T2 7, T3 3); two cases moved to ready. Next: T3 follow-ups." },
      { note_id: "n-3", at: "2026-11-29T10:41:00Z", by: "agent", text: "Lee's send timed out; the loop re-checks GET /accuse every 30 s. Nothing to do yet." },
    ],
    plan: [
      { entry_id: "GJ-2025-0021877", tier: "T3", score: 0.71, why: "a bank statement would settle whether Dana's account received the payment" },
      { entry_id: "GJ-2025-0003318", tier: "T2", score: 0.64, why: "Morgan's payroll entry: the strongest unrequested payroll signal" },
      { entry_id: "GJ-2025-0040112", tier: "T_COVER", score: 0.2, why: "a blind look at the year-end Accounts Payable stratum" },
    ],
    opening: {
      interpretation: "leaning to cash diversion (60% of its available signals); the rules above say how that moves the units",
      worlds: [
        { world: "cash", name: "cash diversion", fired: 3, available: 5, of: 6, signals: [
          { signal_id: "s4.unexplained_payees", fired: true, text: "payees in no supplier or employee list", why: "" },
          { signal_id: "s5.duplicates", fired: true, text: "same-amount invoices of one supplier bunch at short gaps", why: "" },
          { signal_id: "s5.near_limit", fired: false, text: "entries pile up just below approval limits", why: "3 of 12 needed" },
        ] },
        { world: "books", name: "books cooked without cash", fired: 1, available: 4, of: 5, signals: [
          { signal_id: "s3.yearend_credited", fired: false, text: "year-end sales credited after year-end", why: "2% of 5% needed" },
          { signal_id: "s8.tight_target", fired: true, text: "a documented target or covenant missed or met narrowly", why: "" },
        ] },
        { world: "group", name: "people acting together", fired: 0, available: 2, of: 3, signals: [
          { signal_id: "s6.pair_routing", fired: false, text: "one approver for one preparer beyond their own work", why: "not reached" },
          { signal_id: "s6.shared_bank", fired: null, text: "two employees share a bank account", why: "not available: no bank register" },
        ] },
      ],
      split: { T1: 20, T2: 25, T3: 10, T4: 5 },
    },
  };
}

interface MockStep {
  hyp: string | null;
  entries: string[];
  why: string;
  units: number;
  kind?: "control" | "rejected" | "limited" | "unreadable";
  docs?: [string, string][];
  cmp?: [field: string, ledger: string, document: string, meaning: string, evidenceId?: string];
  pts?: [number, number];
  st?: [State, State];
  before: string[];
  after: string[];
}

const STEPS: MockStep[] = [
  { hyp: "H-030", entries: ["GJ-2025-0007711", "GJ-2025-0007719", "GJ-2025-0007732"], why: "Highest exposure with a single approver; three purchase orders one day apart.", units: 3, docs: [["DOC-87001", "served"], ["DOC-87002", "served"], ["DOC-87003", "served"]], cmp: ["purchase_order_total", "3 × $20,400.00", "1 quotation, $61,200.00", "Differs: one purchase, split", "EV-062"], pts: [3, 30], st: ["SUSPICION", "READY_FOR_REVIEW"], before: ["H-030", "H-021", "H-008", "H-019"], after: ["H-021", "H-008", "H-019", "H-017"] },
  { hyp: "H-019", entries: ["GJ-2025-0011203", "GJ-2025-0011240", "GJ-2025-0011262"], why: "Paid in 2 days against 30-day terms; a contract would explain it or confirm it.", units: 3, docs: [["DOC-87210", "served"], ["DOC-87211", "served"], ["DOC-87212", "served"]], cmp: ["payment_terms", "30 days (policy)", "2 days, 2% discount contract", "Explained: counter evidence", "EV-072"], pts: [3, 3], st: ["SUSPICION", "CLEARED_FOR_HYPOTHESIS"], before: ["H-021", "H-008", "H-019", "H-017"], after: ["H-021", "H-008", "H-017", "H-012"] },
  { hyp: null, kind: "control", entries: ["GJ-2025-0030012"], why: "Control request on an entry with no open hypothesis, to check what the rules might be missing.", units: 0, docs: [["DOC-87410", "served"]], cmp: ["amount", "$1,240.00", "$1,240.00", "Match, as expected"], before: ["H-021", "H-008", "H-017", "H-012"], after: ["H-021", "H-008", "H-017", "H-012"] },
  { hyp: "H-017", kind: "unreadable", entries: ["GJ-2025-0015530", "GJ-2025-0015531", "GJ-2025-0015544"], why: "Same invoice number on two payments; the invoices show whether one or two were issued.", units: 3, docs: [["DOC-87655", "served"], ["DOC-87656", "served"], ["DOC-87657", "served"]], cmp: ["invoice_number", "INV-7730 on 2 entries", "INV-7730, issued once", "Differs: paid twice", "EV-022"], pts: [3, 30], st: ["SUSPICION", "EVIDENCE_REQUESTED"], before: ["H-021", "H-008", "H-017", "H-012"], after: ["H-021", "H-017", "H-008", "H-012"] },
  { hyp: "H-008", kind: "rejected", entries: ["GJ-2025-0003318", "GJ-2025-0004410", "GJ-2025-0005502"], why: "Ghost payroll has the largest exposure left; three payslips would confirm the account.", units: 0, pts: [12, 12], st: ["SUSPICION", "SUSPICION"], before: ["H-021", "H-017", "H-008", "H-012"], after: ["H-021", "H-017", "H-008", "H-012"] },
  { hyp: "H-012", kind: "limited", entries: ["GJ-2025-0018207"], why: "One lease invoice separates price drift from an indexed rent clause.", units: 1, docs: [["DOC-88102", "served"]], cmp: ["monthly_rent", "$3,950.00", "$3,950.00", "Match; rate page missing", "EV-042"], pts: [3, 3], st: ["SUSPICION", "SUSPICION"], before: ["H-021", "H-017", "H-008", "H-012"], after: ["H-021", "H-017", "H-008", "H-012"] },
  { hyp: "H-021", entries: ["GJ-2025-0021877", "GJ-2025-0021902"], why: "Top hypothesis H-021; entry serves 2 open hypotheses on the same supplier", units: 2, docs: [["DOC-88213", "served"], ["GJ-2025-0021902", "unavailable"]], cmp: ["supplier_bank_account", "payroll account of p-99901: •••• 4471", "•••• 4471", "Equal: supplier is paid into an employee account", "EV-014"], pts: [12, 39], st: ["EVIDENCE_REQUESTED", "READY_FOR_REVIEW"], before: ["H-021", "H-017", "H-008", "H-012"], after: ["H-021", "H-017", "H-008", "H-012"] },
];

export function createMockRunlog(): RunEvent[] {
  const events: RunEvent[] = [];
  const push = (type: string, fields: Record<string, unknown>) =>
    events.push({ seq: events.length + 1, type, ...fields });
  const ranking = (step: number, ids: string[]) =>
    push("ranking", { step, top: ids.map((hypothesis_id, i) => ({ hypothesis_id, rank: i + 1 })) });

  STEPS.forEach((s, i) => {
    const step = i + 1;
    ranking(step, s.before);
    const hypothesis_ids = s.hyp ? [s.hyp] : [];
    if (s.kind === "rejected") {
      push("pbc_rejected", { step, entry_ids: s.entries, hypothesis_ids, selection_reason: s.why, http_status: 422, code: "CLARIFICATION_REQUIRED", reason: "payroll entries are outside the document pool", units: 0 });
    } else {
      if (s.kind === "limited") push("rate_limited", { step, retry_after_s: 20 });
      push("request", { step, request_id: `R-00${step}`, entry_ids: s.entries, hypothesis_ids, selection_reason: s.why, units: s.units, charged: s.units > 0, cache_hit: false, is_control: s.kind === "control" });
      const docs = s.docs ?? [];
      push("documents", {
        step,
        served: docs.filter((d) => d[1] === "served").map((d) => ({ document_id: d[0] })),
        unavailable: docs.filter((d) => d[1] !== "served").map((d) => ({ entry_id: d[0], status: d[1] })),
      });
      if (s.kind === "unreadable") push("extraction_failed", { step, document_id: "DOC-87657" });
      if (s.cmp) {
        push("comparison", { step, fields: [{ field: s.cmp[0], registry_value: s.cmp[1], document_value: s.cmp[2], match: s.cmp[1] === s.cmp[2], meaning: s.cmp[3] }], evidence_ids: s.cmp[4] ? [s.cmp[4]] : [] });
      }
    }
    if (s.hyp && s.st) {
      push("state_change", { step, hypothesis_id: s.hyp, from: s.st[0], to: s.st[1], evidence_points_before: s.pts?.[0], evidence_points_after: s.pts?.[1] });
    }
    if (i === STEPS.length - 1) ranking(step + 1, s.after);
  });
  return events;
}

// Sample files behind the mock's `view_url`s, so the viewer can be shown without a backend.
const INVOICE_HTML = `<!doctype html><html><head><meta charset="utf-8"><title>Invoice INV-1207</title>
<style>body{font:14px/1.5 Georgia,serif;color:#15181c;margin:40px auto;max-width:620px}
h1{font-size:22px;margin:0}table{border-collapse:collapse;width:100%;margin-top:18px}
td{padding:7px 4px;border-top:1px solid #e2e4df;vertical-align:top}td:first-child{color:#69707a;width:170px}
.top{display:flex;justify-content:space-between}.muted{color:#69707a}</style></head><body>
<div class="top"><div><h1>Mockvale Supply Co</h1><div class="muted">Invoice</div></div>
<div style="text-align:right;font-family:monospace">INV-1207<br>2025-03-25</div></div>
<table>
<tr><td>Bill to</td><td>Mockridge Fabrication, Inc.</td></tr>
<tr><td>Description</td><td>Consulting services, March</td></tr>
<tr><td>Amount due</td><td>$9,800.00</td></tr>
<tr><td>Terms</td><td>Net 30</td></tr>
<tr><td>Bank account</td><td>First Harbor Bank · 0098 2231 4471</td></tr>
<tr><td>Contact</td><td>accounts@mockvale.example</td></tr>
</table>
<p class="muted" style="margin-top:28px">Sample document. Invented data.</p></body></html>`;

const SUPPLIER_LIST_CSV = [
  "supplier_id,supplier_name,tax_id,payment_terms_days,bank_account",
  "supplier-00211,Mitford Packaging,47-1180223,30,…9012",
  "supplier-00212,Moberly Chemical,47-2291044,30,…3378",
  "supplier-00213,Mondrian Logistics,47-0917730,45,…6641",
  "supplier-00214,Morrow Electric,47-3320915,30,…1207",
  "supplier-00215,Mosswood Tooling,47-5540012,30,…7720",
].join("\n");

const EMPLOYEE_REGISTRY_CSV = [
  "employee_id,name,department,manager_id,badge_issued,tax_record",
  "p-99412,Robin X. Sampleton,Finance,p-99230,yes,yes",
  "p-99655,Morgan A. Testwell,Payroll,p-99230,yes,yes",
  "p-99901,Dana Q. Mockford,Purchasing,p-99230,yes,yes",
  "p-99917,Jamie L. Nowhere,Operations,,no,no",
  "p-99108,Casey R. Placeholder,Plant,p-99230,yes,yes",
].join("\n");

export const MOCK_FILES: Record<string, { type: string; body: string }> = {
  "/documents/DOC-88213": { type: "text/html", body: INVOICE_HTML },
  "/records/company/supplier-list.csv": { type: "text/csv", body: SUPPLIER_LIST_CSV },
  "/records/company/employee-registry.csv": { type: "text/csv", body: EMPLOYEE_REGISTRY_CSV },
};
