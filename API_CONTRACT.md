# API contract: pointer for the frontend

The contract itself is `docs/frontend_contract_v0.md` (v0.2, field names frozen). This page only
says where the mocks are, what the backend had to decide on its own, and what looks inconsistent
in the contract.

## Golden mocks

| File | What |
|---|---|
| `tests/golden/snapshot.json` | Full snapshot (§2): 6 people, 5 counterparties (supplier, employee, customer, landlord), 10 edges, 11 entries, 5 hypotheses, 2 findings, 2 requests, 3 documents (one unavailable), 2 accusations (one with `practice_result`) |
| `tests/golden/run.jsonl` | Run log (§3), 31 events: two before/after cards (`step` 5 for R-005, `step` 7 for R-007), one `pbc_rejected` (step 6), verify, review, accusation |
| `tests/golden/documents/doc-99990000000000000a01__payee_setup-ACCT-999900004471.html` | HTML document, `view_url` `/documents/doc-99990000000000000a01` (evidence EV-014) |
| `tests/golden/documents/doc-99990000000000000c01__payroll_register-2025-07.csv` | CSV document, `view_url` `/documents/doc-99990000000000000c01` (evidence EV-031) |

The mock case: H-021 phantom supplier (READY_FOR_REVIEW, finding F-004 passed, review pending;
the AP clerk p-99902 sits next to the culprit p-99901 on Mockvale Supply Co and stays grey),
H-022 split purchases (SUSPICION), H-009 ghost payroll (ACCUSED, practice result filled),
H-031 fast payment (CLEARED_FOR_HYPOTHESIS by a declared interest, counter-evidence EV-041/EV-042),
H-040 period-end sales (SUSPICION, its document request was rejected). All names and IDs are
invented.

Regenerate: `uv run python tests/golden/build_golden.py`. Check: `uv run pytest -q tests/test_contract.py`
(validates every file against the pydantic models in `auditclue/contract.py`, and checks that every
ID cited in the snapshot resolves inside it).

## Shapes the backend proposed (not in the contract examples)

- **`rate_limited` event:** `{"seq","ts","run_id","type":"rate_limited","step":7|null,"entry_ids":[...],"http_status":429,"retry_after_s":2.0|null,"units":0}`
- **`extraction_failed` event:** `{"seq","ts","run_id","type":"extraction_failed","step":7|null,"request_id":"R-007"|null,"document_id":"...","entry_id":"...","parsed_by":"pdf_text","reason":"no text layer"}` (`parsed_by` = the extractor that failed)
- **`withdrawal` event:** `{"seq","ts","run_id","type":"withdrawal","finding_id":"F-004","accusation_id":"acc_...","http_status":200,"reason":"..."|null}`
- **`accusations[].status`:** `not_sent | sent | failed | withdrawn` (the contract shows only `not_sent`).
- **`disclosure_refs` / `delegation_refs`:** lists of `evidence_id`s of the same hypothesis that cite a disclosure or delegation record (the contract shows only `[]`).
- **Nullable where the examples show a value but real data can lack one:** `entries[].subject_id`, `invoice_no` (payroll has none), `preparer_id`, `approver_id`, `request_id`; `hypotheses[].topsis_score`, `rank` (golden: `rank: null` for hypotheses no longer in the ranking); `severity.verified_loss` and `findings[].verified_loss` (null until verified); `requests[].api_request_id`; `ref.page` (null for CSV); `field` ref `document_value` / `registry_value`.
- **`note`** is allowed on every `ref` type (shown only on `row` in the contract).
- **Optional keys** (left out when not set, never sent as an unexpected key): `ref.note`, document `sha256` / `view_url` / `reason`, `practice_result.message`, and `step` / `evidence_points_before` / `evidence_points_after` on `state_change`.
- **Document rule:** `status: "unavailable"` means `document_id: null`; any other status has `document_id`, `filename` and `view_url`.

## Inconsistencies found in the contract

1. **Route count.** §5 says "7 routes" but its table lists 6. The 7th, `POST /accusations/otp`, is only in a bullet below the table. Count: `GET /snapshot`, `GET /runlog`, `GET /documents/{id}`, `POST /findings/{id}/review`, `POST /accusations/otp`, `POST /accusations`, `DELETE /accusations/{id}` = 7.
2. **`profile` placement.** §0 says the budget gains "`floor` and `profile`"; the §2 example puts `profile` at the snapshot top level and not in `budget`. We follow §2.
3. **`accusations[].status`** has no enum in §1 (see proposal above).
4. **"The finding becomes `WITHDRAWN`"** (§5 DELETE), but findings have no `state`. Our reading: the finding's `external_status` becomes `withdrawn`, the accusation's `status` becomes `withdrawn`, and the hypothesis/edges/nodes take state `WITHDRAWN`.
5. **`interested_party`** is a role in the §1 `role` enum, but in `edges[].roles` it is a boolean next to integer counts. In `hypotheses[].persons[].roles` and `responsibility_basis` it is a string in a list.
6. **`practice_result.message`** appears in the §2 note but not in the §3 `accusation` event, so it is optional.
7. **The §2 example does not resolve its own references:** H-022 (in `requests`) is not in `hypotheses`; GJ-2025-0021902, GJ-2025-0022015 and GJ-2025-0021880 are not in `entries`. §2 says an unresolvable ref never reaches the snapshot, so a real snapshot must include them. The golden snapshot resolves everything (`check_references` returns no problems).
8. **`rank` of a hypothesis that left the ranking.** The §2 example keeps H-021 at `rank: 1` while READY_FOR_REVIEW, but the §3 `ranking` at step 8 gives rank 1 to H-022. Golden uses `rank: null` for hypotheses outside the current ranking and keeps their last `topsis_score`.
9. **`row` and `passage` refs have no route.** They carry `file` (a company records path such as `company/authority-matrix.csv`), not a `document_id`, but §4 only serves `/documents/{document_id}`, while §2 says every ref is clickable. Needs either a records route or a `document_id` on those refs. Not decided here; the golden data uses `field` refs for anything in a served document.
10. **`page` for CSV.** §4 says `field`/`passage` refs carry `page`; a CSV has no pages, so `page` is null there.
11. **Not mock data:** `labels.company` in the §2 example is the real company name from the practice data, despite "mock names do not occur in the practice data". Golden uses "Mockridge Fabrication, Inc.".
12. **ID formats.** The example uses `doc_8f2a41`; the practice API uses `doc-` plus 20 hex characters, with filenames `<document_id>__<kind>-<subject>.<ext>`. Golden follows the real format. Treat all IDs as opaque strings and URL-encode them: `subject_id` contains `:` and spaces, `edge_id` contains `|`.
13. **Fields that differ between snapshot and event:** the `request` event has `budget_spent` but no `api_request_id`; the `stage0` event has no `ledger_lines`; `documents.served[]` items have no `filename`/`status`; `state_change` at seq 72 has no `step`. Modelled as shown.
14. **Free strings with no enum:** `hidden_links[].type`, `pbc_rejected.code` / `reason`, `run_end.stop_reason`, `failed_checks[]`, `dropped_criteria[]`, `entries[].source`.
