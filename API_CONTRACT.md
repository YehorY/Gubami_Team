# API contract: pointer for the frontend

The contract itself (Frontend Contract v0.2, field names frozen) is shared in the team; it is not
in this repo. This page only says where the mocks are, what the backend decided on its own, and
what looks inconsistent in the contract. The pydantic models in `auditclue/contract.py` are the
executable version of the contract.

## Golden mocks

| File | What |
|---|---|
| `tests/golden/snapshot.json` | Full snapshot (§2) after step 11: 7 people, 6 counterparties (supplier, employee, customer, landlord), 12 edges, 15 entries, 7 hypotheses covering every state except `UNFLAGGED` and `WITHDRAWN`, 5 findings (passed / failed / approved / rejected / pending), 5 requests (one control, one cache hit), 5 documents (HTML, CSV, two PDFs, one unavailable), 3 accusations (one with `practice_result`) |
| `tests/golden/run.jsonl` | Run log (§3), 63 events: before/after cards for steps 5, 7, 8 (control), 9, 10 (cache hit); `pbc_rejected` (step 6); `rate_limited` (step 11); verify; reviews (approved and rejected); accusation; `run_end` |
| `tests/golden/documents/doc-99990000000000000a01__payee_setup-ACCT-999900004471.html` | HTML (EV-014) |
| `tests/golden/documents/doc-99990000000000000c01__payroll_register-2025-07.csv` | CSV (EV-031) |
| `tests/golden/documents/doc-99990000000000000b01__expense_receipt-99601.pdf` | PDF with a text layer (EV-070) |
| `tests/golden/documents/doc-99990000000000000b02__rent_invoice-99505.pdf` | PDF from the control sample (EV-060) |

Each document is served at `view_url` = `/documents/<document_id>`.

The mock case:

| Hypothesis | Scheme | State | What it shows |
|---|---|---|---|
| H-021 | phantom_supplier | READY_FOR_REVIEW | Finding F-004 passed, review pending. Clerk p-99902 sits next to culprit p-99901 on Mockvale Supply Co and stays grey. |
| H-022 | split_purchases | SUSPICION | Finding F-005 failed verification (`failed_checks`). |
| H-009 | ghost_payroll | ACCUSED | `practice_result` filled. |
| H-070 | expense_claims | APPROVED_FOR_SUBMISSION | Approved, not yet sent. |
| H-060 | duplicate_payments | SUSPICION | Found by control request R-008, then cache-hit request R-010. Finding F-006 passed, the auditor rejected it with a reason, and the hypothesis went back to SUSPICION. |
| H-040 | period_end_sales | EVIDENCE_REQUESTED | Its request was rate-limited and the run stopped. |
| H-031 | fast_payment | CLEARED_FOR_HYPOTHESIS | Cleared by a declared interest (EV-041 from `disclosures/all.csv`). |

All names and IDs are invented.

Regenerate: `uv run python tests/golden/build_golden.py`. Check: `uv run pytest -q tests/test_contract.py`. The tests check that:
- every file validates against the models;
- every ID the snapshot cites resolves inside it;
- the run log's state changes chain up to the snapshot states;
- ranks and budget agree between the log and the snapshot;
- the builder reproduces the files byte for byte.

## Shapes and rules the backend proposed (not in the contract examples)

- **`rate_limited` event:** `{"seq","ts","run_id","type":"rate_limited","step":11|null,"entry_ids":[...],"http_status":429,"retry_after_s":30.0|null,"units":0}`
- **`extraction_failed` event:** `{"seq","ts","run_id","type":"extraction_failed","step":7|null,"request_id":"R-007"|null,"document_id":"...","entry_id":"...","parsed_by":"pdf_text","reason":"no text layer"}`. `parsed_by` is the extractor that failed.
- **`withdrawal` event:** `{"seq","ts","run_id","type":"withdrawal","finding_id":"F-004","accusation_id":"acc_...","http_status":200,"reason":"..."|null}`
- **`accusations[].status`:** `not_sent | sent | failed | withdrawn`. The contract shows only `not_sent`.
- **`disclosure_refs` / `delegation_refs`:** lists of `evidence_id`s of the same hypothesis that cite a disclosure or delegation record. The contract shows only `[]`.
- **`evidence_id` is unique across the whole snapshot,** not just within one hypothesis.
- **`topsis_score` / `rank`:** nullable in the model, never null in golden data. `rank` is 1..N over all hypotheses, ordered by `topsis_score`.
- **Nullable where the examples show a value but real data can lack one:**
  - `entries[]`: `subject_id`, `invoice_no` (payroll entries have none), `preparer_id`, `approver_id`, `request_id`;
  - `severity.verified_loss` and `findings[].verified_loss` (null until verified);
  - `requests[].api_request_id` (null for a cache hit, which makes no API call);
  - `ref.page` (null for CSV);
  - `field` ref `document_value` / `registry_value`.
- **Optional keys:** `ref.note` (allowed on every ref type), document `sha256` / `view_url` / `reason`, `practice_result.message`, and `step` / `evidence_points_before` / `evidence_points_after` on `state_change`. The backend never sends these as `null`, it leaves them out. **Absent and null mean the same for them.** Required keys that may be null (`document_id`, `practice_result`, `review.decision`, ...) are always present.
- **Documents:** `status: "unavailable"` means `document_id: null`. Any other status has `document_id`, `filename` and `view_url`, and `served` also has `sha256` and `content_type`. In the `documents` event, `unavailable[].status` is never `served`.
- **Strict types:** numbers and booleans are never strings, and `1` is not `true`. Dates are `YYYY-MM-DD`; timestamps are ISO 8601 with a zone (`2026-11-28T09:00:00Z`). `state_change` uses the key `from`.
- **Readings of the state machine used in golden data:**
  - A hypothesis enters `EVIDENCE_REQUESTED` when its request is sent (or queued, if rate-limited), and returns to `SUSPICION` when the documents are read.
  - A rejected review sends the hypothesis back to `SUSPICION`.
  - A request that serves only cached documents has `cache_hit: true`, `charged: false`, `units: 0`.
  - `budget.spent` includes control units; `control_spent` counts them separately.
  - An entry requested twice keeps the first `request_id`.
- **Row highlighting in CSV documents is not in the contract.** A `field` ref into a CSV locates the row only in its free-text `note` (e.g. "row 7 (...) vs row 3 (...)").

## Inconsistencies and open questions in the contract

1. **Route count.** §5 says "7 routes" but its table lists 6. The 7th, `POST /accusations/otp`, is only in a bullet below the table. Count: `GET /snapshot`, `GET /runlog`, `GET /documents/{id}`, `POST /findings/{id}/review`, `POST /accusations/otp`, `POST /accusations`, `DELETE /accusations/{id}` = 7.
2. **`profile` placement.** §0 says the budget gains "`floor` and `profile`"; the §2 example puts `profile` at the snapshot top level and not in `budget`. We follow §2.
3. **`accusations[].status`** has no enum in §1 (see proposal above).
4. **"The finding becomes `WITHDRAWN`"** (§5 DELETE), but findings have no `state`. Our reading: the finding's `external_status` becomes `withdrawn`, the accusation's `status` becomes `withdrawn`, and the hypothesis/edges/nodes take state `WITHDRAWN`.
5. **`interested_party`** is a role in the §1 `role` enum, but in `edges[].roles` it is a boolean next to integer counts. In `hypotheses[].persons[].roles` and `responsibility_basis` it is a string in a list.
6. **`practice_result.message`** appears in the §2 note but not in the §3 `accusation` event, so it is optional.
7. **The §2 example does not resolve its own references:** H-022 (in `requests`) is not in `hypotheses`; GJ-2025-0021902, GJ-2025-0022015 and GJ-2025-0021880 are not in `entries`. §2 says an unresolvable ref never reaches the snapshot, so a real snapshot must include them. The golden snapshot resolves everything.
8. **Question: is `ranking.top` a top-N cut?** We assume yes: it lists the first N of the full ranking, and every hypothesis in the snapshot keeps an integer `rank` and its `topsis_score`, including READY_FOR_REVIEW, ACCUSED and CLEARED ones (as the §2 example does for H-021). Golden ranking events list the top 5.
9. **`row` and `passage` refs have no route.** They carry `file` (a records path such as `company/authority-matrix.csv` or `disclosures/all.csv`), not a `document_id`, but §4 only serves `/documents/{document_id}`, while §2 says every ref is clickable. Needs either a records route or a `document_id` on those refs. Not decided here.
10. **`page` for CSV.** §4 says `field`/`passage` refs carry `page`; a CSV has no pages, so `page` is null there.
11. **Not mock data:** `labels.company` in the §2 example is the real company name from the practice data, despite "mock names do not occur in the practice data". Golden uses "Mockridge Fabrication, Inc.".
12. **ID formats.** The example uses `doc_8f2a41`; the practice API uses `doc-` plus 20 hex characters, with filenames `<document_id>__<kind>-<subject>.<ext>`. Golden follows the real format. Treat all IDs as opaque strings and URL-encode them: `subject_id` contains `:` and spaces, `edge_id` contains `|`.
13. **Fields that differ between snapshot and event:** the `request` event has `budget_spent` but no `api_request_id`; the `stage0` event has no `ledger_lines`; `documents.served[]` items have no `filename`/`status`; `state_change` at seq 72 has no `step`. Modelled as shown.
14. **Free strings with no enum:** `hidden_links[].type`, `pbc_rejected.code` / `reason`, `run_end.stop_reason`, `failed_checks[]`, `dropped_criteria[]`, `entries[].source`.
15. **Subject kinds:** §0 lists subject kinds without `internal`; §1 includes it. Harmless; the model accepts `internal`.
16. **Enum name vs field name:** §1 calls the enum `subject.kind`, but the field on a subject node is `subject_kind` (`kind` is `"subject"`). We use the field name.
